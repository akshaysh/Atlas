"""The HTTP server of the hosted handler, as Amazon Bedrock AgentCore Runtime expects it.

``python -m atlas.agentcore_http`` listens on port 8080. ``GET /ping`` tells that the server is
up, and ``POST /invocations`` passes a request to ``hosted_blueprint_handler``. Only the
environment of the server configures it, see ``config_from_env``.

The server does not authenticate anyone: AgentCore does, with IAM, before it passes a request on.
Neither the content of a request nor that of an answer is logged.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

from atlas import __version__
from atlas.cartographer.agentcore import (
    AgentCoreError,
    AgentCoreServerConfig,
    _check_allowed,
    _check_deadline,
    hosted_blueprint_handler,
)
from atlas.cartographer.backend import _refuse_constant
from atlas.catalog import (
    CatalogBlockedError,
    CatalogConfig,
    CatalogError,
    CatalogNotFoundError,
    _error_text,
    create_catalog_resolver,
)

DEFAULT_HOST, DEFAULT_PORT = "0.0.0.0", 8080

_LOGGER = logging.getLogger(__name__)
_LENGTH = re.compile(r"[0-9]{1,15}")
_READ_BYTES = 64 * 1024
_BODY_SECONDS = 30.0


def config_from_env(env: Mapping[str, str] | None = None) -> AgentCoreServerConfig:
    """The settings of the server from ``env``, by default the environment of the process.

    ``ATLAS_BEDROCK_MODEL``, ``ATLAS_BEDROCK_REGION``, ``ATLAS_BEDROCK_ALLOWED_MODELS`` and
    ``ATLAS_BEDROCK_ALLOWED_REGIONS`` are required. Lists have commas between their items.

    ``ATLAS_CATALOG_SOURCE`` lets requests name a design. It needs
    ``ATLAS_CATALOG_ALLOWED_NAMESPACES``; the other settings of the catalog are ignored without
    it. ``ATLAS_CATALOG_REGION`` and ``ATLAS_CATALOG_ALLOWED_REGIONS`` default to those of
    Bedrock.

    Raises:
        AgentCoreError: A required setting is missing, or the model or a region is not allowed.
        CatalogError: The source of the catalog, or the owner of its bucket, is not valid.
    """
    values = os.environ if env is None else env

    def text(name: str) -> str:
        return values.get(name, "").strip()

    def items(name: str) -> tuple[str, ...]:
        return tuple(item for part in text(name).split(",") if (item := part.strip()))

    config = AgentCoreServerConfig(
        model_id=text("ATLAS_BEDROCK_MODEL"),
        region=text("ATLAS_BEDROCK_REGION"),
        allowed_models=items("ATLAS_BEDROCK_ALLOWED_MODELS"),
        allowed_regions=items("ATLAS_BEDROCK_ALLOWED_REGIONS"),
    )
    source = text("ATLAS_CATALOG_SOURCE")
    namespaces = items("ATLAS_CATALOG_ALLOWED_NAMESPACES")
    required = {
        "ATLAS_BEDROCK_MODEL": config.model_id,
        "ATLAS_BEDROCK_REGION": config.region,
        "ATLAS_BEDROCK_ALLOWED_MODELS": config.allowed_models,
        "ATLAS_BEDROCK_ALLOWED_REGIONS": config.allowed_regions,
    }
    if source:
        required["ATLAS_CATALOG_ALLOWED_NAMESPACES"] = namespaces
    if missing := [name for name, value in required.items() if not value]:
        raise AgentCoreError(f"these environment variables are required: {', '.join(missing)}")
    if source:
        catalog = CatalogConfig(
            source=source,
            allowed_namespaces=namespaces,
            expected_bucket_owner=text("ATLAS_CATALOG_EXPECTED_BUCKET_OWNER") or None,
            aws_profile=text("ATLAS_CATALOG_AWS_PROFILE") or None,
            region=text("ATLAS_CATALOG_REGION") or config.region,
            allowed_regions=items("ATLAS_CATALOG_ALLOWED_REGIONS") or config.allowed_regions,
        )
        config = replace(config, catalog=catalog, catalog_allowed_namespaces=namespaces)
    _check(config)
    return config


def create_server(
    config: AgentCoreServerConfig,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    model_runner: Callable[[str], str] | None = None,
) -> ThreadingHTTPServer:
    """A server that listens, and answers once its ``serve_forever`` is called.

    ``model_runner`` replaces Bedrock, see ``hosted_blueprint_handler``. Raises
    ``AgentCoreError`` or ``CatalogError`` for a ``config`` that no request could succeed with.
    """
    _check(config)
    if isinstance(config.catalog, CatalogConfig):
        # One for all requests, as it keeps its connection and the files it has verified.
        resolver = create_catalog_resolver(config.catalog, tool_version=__version__)
        config = replace(config, catalog=resolver)
    return _Server((host, port), config, model_runner)


def main() -> int:
    """Serve until the process is stopped. Returns 1 if the environment is not valid."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        server = create_server(config_from_env())
    except (AgentCoreError, CatalogError, OSError) as error:
        _LOGGER.error("cannot start: %s", error)
        return 1
    with server, suppress(KeyboardInterrupt):
        _LOGGER.info("listening on port %d", server.server_port)
        server.serve_forever()
    return 0


def _check(config: AgentCoreServerConfig) -> None:
    """Refuse at the start what would otherwise fail each request."""
    _check_allowed("model", config.model_id, config.allowed_models)
    _check_allowed("region", config.region, config.allowed_regions)
    _check_deadline(config.deadline_seconds)
    catalog = config.catalog
    if isinstance(catalog, CatalogConfig):
        create_catalog_resolver(catalog)  # which checks the settings, but opens nothing
        if "://" in catalog.source:
            _check_allowed("catalog region", catalog.region or "", catalog.allowed_regions)


class _Server(ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        config: AgentCoreServerConfig,
        model_runner: Callable[[str], str] | None,
    ) -> None:
        self.config = config
        self.model_runner = model_runner
        super().__init__(address, _Handler)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = _BODY_SECONDS  # of each operation on the socket

    def do_GET(self) -> None:  # noqa: N802  # the name that http.server looks for
        if self._route() == "/ping":
            self._answer(HTTPStatus.OK, {"status": "Healthy"})
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        status, answer = self._invoke()
        self._answer(status, answer)

    def _invoke(self) -> tuple[HTTPStatus, dict]:
        """The status and the answer for a request, whatever goes wrong."""
        server = cast(_Server, self.server)
        try:
            body = self._read_body(server.config.max_payload_bytes)
            if self._route() != "/invocations":
                return _failure(HTTPStatus.NOT_FOUND)
            result = hosted_blueprint_handler(
                _parse(body), server.config, model_runner=server.model_runner
            )
            json.dumps(result)  # so that a failure to do so is answered as well
            return HTTPStatus.OK, result
        except CatalogBlockedError as error:
            return _failure(HTTPStatus.FORBIDDEN, str(error))
        except (AgentCoreError, CatalogNotFoundError) as error:
            _LOGGER.info("request refused or failed: %s", type(error).__name__)
            return _failure(HTTPStatus.BAD_REQUEST, str(error))
        except TimeoutError:
            return _failure(HTTPStatus.REQUEST_TIMEOUT)
        except CatalogError as error:
            # Tells of the storage of the catalog, which is no concern of the caller.
            _LOGGER.error("the catalog cannot be used: %s", _error_text(error))
            return _failure(HTTPStatus.SERVICE_UNAVAILABLE, "the design catalog cannot be used")
        except Exception as error:
            # Its message, and a traceback too, could quote the request.
            _LOGGER.error("unexpected error: %s", type(error).__name__)
            return _failure(HTTPStatus.INTERNAL_SERVER_ERROR)

    def _route(self) -> str:
        return self.path.partition("?")[0]

    def _read_body(self, limit: int) -> bytes:
        given = self.headers.get("Content-Length", "")
        if "Transfer-Encoding" in self.headers or not _LENGTH.fullmatch(given):
            raise AgentCoreError("invalid request: a Content-Length is required")
        length = int(given)
        if length > limit:
            raise AgentCoreError(f"invalid request: it has {length} bytes, more than {limit}")
        # The timeout of the socket alone would let a client send one byte at a time.
        deadline = time.monotonic() + _BODY_SECONDS
        body = bytearray()
        while len(body) < length:
            if time.monotonic() >= deadline:
                raise TimeoutError
            chunk = self.rfile.read1(min(_READ_BYTES, length - len(body)))
            if not chunk:
                raise AgentCoreError("invalid request: it ended early")
            body += chunk
        return bytes(body)

    def _answer(self, status: HTTPStatus, data: dict) -> None:
        content = json.dumps(data).encode("utf-8")
        with suppress(ConnectionError, TimeoutError):  # of a client that is gone
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Answer in JSON, without ``message``, which may quote the request."""
        self._answer(*_failure(HTTPStatus(code)))

    def log_message(self, format: str, *args: object) -> None:
        """Log nothing: the arguments quote the request, and the handler logs its metadata."""

    def version_string(self) -> str:
        return "atlas"


def _failure(status: HTTPStatus, message: str = "") -> tuple[HTTPStatus, dict]:
    return status, {"error": message or status.phrase}


def _parse(body: bytes) -> object:
    try:
        return json.loads(body, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        raise AgentCoreError("invalid request: it is not valid JSON") from None


if __name__ == "__main__":
    sys.exit(main())
