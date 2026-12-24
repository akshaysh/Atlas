"""The read-only tools of the agent.

A repository is untrusted and so is what an agent asks for. Files are only read inside the
repository, never through a link, and secrets are removed from everything that is returned,
including the messages of errors.
"""
from __future__ import annotations

import codecs
import fnmatch
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import fields, is_dataclass, replace
from pathlib import Path, PureWindowsPath

from repo_atlas.analyzer import _ignore_rules, _IgnoreRule
from repo_atlas.arch_view import arch_schema
from repo_atlas.brief import AtlasBrief, load_brief
from repo_atlas.calypso import build_llm_context
from repo_atlas.design import (
    BUILTIN_PRESETS,
    PROFILE_FILENAME,
    DesignProfile,
    _read,
    _resolve_local,
    load_profile,
)
from repo_atlas.dione import validate_arch_spec
from repo_atlas.render import _is_within, load_content, render_reports
from repo_atlas.session import AtlasSession
from repo_atlas.style_lint import lint_artifact
from repo_atlas.system_map import _is_link

_MAX_FILE_READS = 12
_MAX_BYTES = 16_384
_LOOKAHEAD_BYTES = 16_384  # read past a cut, to recognize a secret that spans it
_CHUNK_BYTES = 1 << 20


def _check_positive(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer, not {value!r}")


# -- secrets ---------------------------------------------------------------

_REDACTED = "[REDACTED]"
_SECRET = re.compile(
    # A private key. Without its end, everything that may still belong to it.
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
    r"(?:.*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|[\w\s+/=\\:,.#\"'-]*)"
    # An AWS access key id, and the values that go with it, which only their name tells.
    r"|A[KS]IA[A-Z0-9]{16,}"
    r"|(?P<name>(?i:aws_?(?:secret_?(?:access_?)?key|session_?token))[\"']?\s*[:=]\s*[\"']?)"
    r"[A-Za-z0-9/+=]{16,}"
    # Tokens of Anthropic, GitHub and OpenAI. "sk-" also ends words such as "task-".
    r"|sk-ant-[\w-]{6,}"
    r"|gh[opsur]_[A-Za-z0-9]{10,}"
    r"|github_pat_\w{10,}"
    r"|(?:(?<![A-Za-z0-9])|(?<=\\[nrt]))sk-[\w-]{16,}"
    # Whatever follows "Bearer", even in prose: a short token looks like any other word.
    r"|(?P<scheme>(?i:bearer)\s+)[\w.~+/=-]+"
    # Tokens of Google, Slack, GitLab, Stripe and npm, and JSON Web Tokens.
    r"|AIza[\w-]{35}"
    r"|xox[a-z]-[\w-]{10,}|xapp-[\w-]{10,}"
    r"|glpat-[\w-]{16,}"
    r"|(?:(?<![A-Za-z0-9])|(?<=\\[nrt]))[rs]k_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|npm_[A-Za-z0-9]{30,}"
    r"|eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]+"
    # The password in a URL.
    r"|(?P<url>\b[A-Za-z][A-Za-z0-9+.-]{1,20}://[^\s:/@\"'<>]{0,100}:)[^\s/@\"'<>${}]+(?=@)"
    # A literal that is assigned to a telling name, in quotes or as in an .env file. Without
    # either it could be a type or a variable, which is no secret.
    r"|(?P<phrase>(?i:passw(?:or)?d|passphrase)(?:\\?[\"'])?\s*[:=]\s*\\?[\"'])"
    r"[^\r\n\"'\\<>${}]{6,}(?=\\?[\"'])"
    r"|(?P<quoted>(?i:secret(?:_?key)?|(?:api|access|private)_?key"
    r"|(?:access|api|auth|bot|refresh)_?token)(?:\\?[\"'])?\s*[:=]\s*\\?[\"'])"
    r"[^\s\"'\\<>${}]{6,}(?=\\?[\"'])"
    # "token" alone is also a word of parsers, so here the value needs a digit.
    r"|(?P<token>(?i:token)(?:\\?[\"'])?\s*[:=]\s*\\?[\"'])(?=[^\s\"'\\\d]*\d)"
    r"[^\s\"'\\<>${}]{8,}(?=\\?[\"'])"
    r"|(?P<env>(?:PASSW(?:OR)?D|SECRET(?:_KEY)?|(?:API|ACCESS|PRIVATE)_KEY|TOKEN)=)"
    r"[^\s\"'\\()\[\]<>${},;]{6,}(?=[\s\\<\"']|\Z)",
    re.DOTALL)


def redact_secrets(text: str) -> str:
    """Replace keys, API and bearer tokens and literal passwords with ``[REDACTED]``.

    Only what looks like one is found, so this is no reason to read a file with secrets.
    """
    return _redact(text, len(text))


def _redact(text: str, end: int) -> str:
    """The first ``end`` characters without secrets, even one that goes on after them."""
    parts, position = [], 0
    for match in _SECRET.finditer(text):
        if match.start() >= end:
            break
        kept = match[match.lastgroup] if match.lastgroup else ""  # what tells of the secret
        parts += (text[position:match.start()], kept, _REDACTED)
        position = match.end()
    return "".join([*parts, text[position:end]])


def _redacted[T](value: T) -> T:
    """A copy of a JSON value or a dataclass in which no text has a secret."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {_redacted(key): _redacted(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return type(value)(map(_redacted, value))
    if is_dataclass(value):
        return replace(value, **{field.name: _redacted(getattr(value, field.name))
                                 for field in fields(value)})
    return value


@contextmanager
def _redacted_errors() -> Iterator[None]:
    """Raise every error of a tool as a ``ValueError`` that quotes no secret."""
    try:
        yield
    except (OSError, ValueError) as error:
        raise ValueError(redact_secrets(str(error))) from None


# -- files -----------------------------------------------------------------

# In lower case, of files and of folders.
_SENSITIVE_NAMES = (
    ".env", ".env.*", "*.env", ".envrc", "*credentials*",
    "secret.yaml", "secret.yml", "secret.json", "secret.toml",
    "secrets.yaml", "secrets.yml", "secrets.json", "secrets.toml",
    "*.pem", "*.key", "*.p12", "*.pfx", "*.ppk", "*.jks", "*.keystore", "*.kdbx",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".ssh", ".aws", ".gnupg",
    ".npmrc", ".pypirc", ".netrc", "_netrc", ".pgpass", ".htpasswd",
    "*.tfstate", "*.tfstate.*", "*.tfvars",
)


def _locate(root: Path, rel_path: str) -> tuple[Path, str]:
    """The file at ``rel_path`` and its name in the repository, if it may be read.

    Every part has to be listed in its folder. So no other spelling that Windows accepts,
    such as a short name, a stream or a trailing dot, gets around the checks.
    """
    if not isinstance(rel_path, str) or not rel_path:
        raise ValueError("path must be a non-empty string")
    asked = PureWindowsPath(rel_path)  # knows the separators and roots of every system
    if asked.drive or asked.root:
        raise ValueError(f"refused {rel_path!r}: the path must be relative to the repository")
    if ".." in asked.parts:
        raise ValueError(f"refused {rel_path!r}: the path must not contain '..'")
    path, parts, levels = root, (), []
    for index, part in enumerate(asked.parts, 1):
        levels.append(_ignore_rules(path))
        entry = _entry(path, part)
        if entry is None:
            raise ValueError(f"there is no file {rel_path!r}")
        path /= entry.name
        parts += (entry.name,)
        attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or _is_link(path):
            raise ValueError(f"refused {rel_path!r}: it is or goes through a link or another "
                             "reparse point")
        name = entry.name.lower()
        if name == ".git" or any(fnmatch.fnmatchcase(name, p) for p in _SENSITIVE_NAMES):
            raise ValueError(f"refused {rel_path!r}: it may contain credentials")
        is_dir = stat.S_ISDIR(path.lstat().st_mode)
        if _is_ignored(levels, parts, is_dir):
            raise ValueError(f"refused {rel_path!r}: it is ignored by git")
        if not is_dir and index < len(asked.parts):
            raise ValueError(f"there is no file {rel_path!r}")
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"not a file: {rel_path!r}")
    return path, "/".join(parts)


def _entry(folder: Path, name: str) -> os.DirEntry[str] | None:
    with os.scandir(folder) as entries:
        return next((entry for entry in entries
                     if os.path.normcase(entry.name) == os.path.normcase(name)), None)


def _is_ignored(levels: list[list[_IgnoreRule]], parts: tuple[str, ...], is_dir: bool) -> bool:
    """Whether git ignores a path, by the rules of each folder on the way to it.

    As in git, the last rule of the innermost folder that has a matching one decides.
    """
    for depth, rules in reversed([*enumerate(levels)]):
        for rule in reversed(rules):
            if rule.matches(parts[depth:], is_dir):
                return not rule.negated
    return False


@_redacted_errors()
def read_repo_file(repo_root: Path, rel_path: str, *, max_bytes: int = _MAX_BYTES) -> dict:
    """The start of a text file of a repository, without secrets.

    Returns ``path``, ``content``, ``truncated`` and ``bytes_read``, the size of the part of
    the file that ``content`` stands for: at most ``max_bytes``, and never half a character.
    Raises ``ValueError`` for a path that leaves the repository or goes through a link, for
    a file that is binary, ignored by git or named like one with credentials, and for one
    that cannot be read.
    """
    _check_positive("max_bytes", max_bytes)
    path, name = _locate(_resolve_local(Path(repo_root)), rel_path)
    with path.open("rb") as file:
        chunk = data = file.read(max_bytes + _LOOKAHEAD_BYTES)
        while chunk:  # a NUL anywhere makes the file binary
            if b"\0" in chunk:
                raise ValueError(f"refused {rel_path!r}: it is a binary file")
            chunk = file.read(_CHUNK_BYTES)
    truncated = len(data) > max_bytes
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    start = decoder.decode(data[:max_bytes], final=not truncated)
    return {"path": redact_secrets(name),
            "content": _redact(data.decode("utf-8", errors="replace"), len(start)),
            "truncated": truncated,
            "bytes_read": min(len(data), max_bytes) - len(decoder.getstate()[0])}


# -- tools -----------------------------------------------------------------


class AtlasToolset:
    """The tools of an agent for one repository. Nothing is written.

    Every tool raises ``ValueError`` for whatever goes wrong, with a message for the agent.
    The overrides of ``session`` apply to all of them: the agent gets to know the areas by the
    names that the session gives them, and uses those in its blueprint.
    """

    @_redacted_errors()
    def __init__(self, repo_root: Path, *, max_file_reads: int = _MAX_FILE_READS,
                 max_bytes_per_file: int = _MAX_BYTES,
                 session: AtlasSession | None = None) -> None:
        _check_positive("max_file_reads", max_file_reads)
        _check_positive("max_bytes_per_file", max_bytes_per_file)
        self._root = _resolve_local(Path(repo_root))
        if not self._root.is_dir():
            raise ValueError(f"not a directory: {str(repo_root)!r}")
        self._max_file_reads = max_file_reads
        self._max_bytes_per_file = max_bytes_per_file
        self._file_reads = 0
        self._session = session

    @_redacted_errors()
    def get_context(self) -> dict:
        """What is known about the repository, see ``build_llm_context``."""
        return _redacted(build_llm_context(self._root, session=self._session))

    @_redacted_errors()
    def read_repo_file(self, rel_path: str) -> dict:
        """Read a file, see the function of this name. A refused one is not counted.

        What the session excludes is refused too.
        """
        if self._file_reads >= self._max_file_reads:
            raise ValueError(f"all {self._max_file_reads} file reads are used up")
        if self._session is not None:
            name = _locate(self._root, rel_path)[1]  # as it is spelled on the disk
            if any(_is_within(name, path) for path in self._session.overrides.exclude_paths):
                raise ValueError(f"refused {rel_path!r}: the session excludes it")
        result = read_repo_file(self._root, rel_path, max_bytes=self._max_bytes_per_file)
        self._file_reads += 1
        return result

    @_redacted_errors()
    def validate_arch(self, spec: dict | None = None, *, strict: bool = False) -> dict:
        """Check a blueprint, by default the repository's own, see ``validate_arch_spec``."""
        # The agent knows the names of the session; the repository's own file has the others.
        return _redacted(validate_arch_spec(
            self._root, spec, strict=strict, session=self._session,
            session_names=spec is not None).to_dict())

    @_redacted_errors()
    def build_atlas(self, brief: dict | None = None) -> dict[str, str]:
        """The reports by file name, for ``brief`` or else the repository's own brief."""
        chosen = self._brief() if brief is None else AtlasBrief.from_dict(brief)
        profile = self._profile(chosen.design)
        # Before rendering, as escaped text would hide a secret.
        content = _redacted(load_content(self._root, brief=chosen, session=self._session))
        return {name: text if name.endswith(".json") else redact_secrets(text)
                for name, text in render_reports(content, profile).items()}

    @_redacted_errors()
    def check_style(self, content: str, design: str | None = None) -> dict:
        """Check HTML, SVG or CSS against ``design``, by default that of ``build_atlas``."""
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        profile = self._profile(self._brief().design if design is None else design)
        violations = [violation.to_dict() for violation in lint_artifact(content, profile)]
        return _redacted({"valid": not violations, "profile": profile.name,
                          "violations": violations})

    def tool_schemas(self) -> list[dict]:
        """The name, the description and the JSON Schema of the input of each tool."""
        brief = AtlasBrief.json_schema()
        design = {**brief["properties"]["design"],
                  "description": "A design preset or the path of a profile file in the "
                                 "repository; null for the design of the repository."}
        brief["properties"]["design"] = design
        blueprint = arch_schema()
        for schema in (brief, blueprint):
            del schema["$schema"]  # only belongs at the root
        return [
            _tool("get_context",
                  "What static analysis knows about the repository: its areas, connections, "
                  "entrypoints and external packages, and the schema of a blueprint.", {}),
            _tool("read_repo_file",
                  f"Read the first {self._max_bytes_per_file} bytes of a text file. Secrets are "
                  f"redacted. At most {self._max_file_reads} files can be read.",
                  {"rel_path": {"type": "string", "minLength": 1,
                                "description": "The path relative to the repository."}},
                  ["rel_path"]),
            _tool("validate_arch",
                  "Check a blueprint of the architecture against the repository.",
                  {"spec": {"description": "The blueprint; null for the repository's own.",
                            "anyOf": [blueprint, {"type": "null"}], "default": None},
                   "strict": {"type": "boolean", "default": False,
                              "description": "Whether warnings make it invalid too."}}),
            _tool("build_atlas",
                  "Build the reports of the repository: graph.json, report.md and report.html.",
                  {"brief": {"description": "What the atlas is for; null for the "
                                            "repository's own brief.",
                             "anyOf": [brief, {"type": "null"}], "default": None}}),
            _tool("check_style",
                  "Check an HTML or SVG document or a style sheet against a design.",
                  {"content": {"type": "string", "description": "The text to check."},
                   "design": design},
                  ["content"]),
        ]

    def _brief(self) -> AtlasBrief:
        return load_brief(repo_root=self._root)

    def _profile(self, design: str | None) -> DesignProfile:
        """The profile ``design``, else the repository's own.

        A brief and a profile can name any file, so each one is checked before it is read.
        """
        if design is None:
            if not os.path.lexists(self._root / PROFILE_FILENAME):
                return load_profile()
            design = PROFILE_FILENAME
        if design in BUILTIN_PRESETS:
            return load_profile(design)
        first, name = _locate(self._root, design)
        path, seen = first, set()
        while path not in seen:  # the loader reports a circle
            seen.add(path)
            parent = _read(path).get("extends")
            if parent is None or parent in BUILTIN_PRESETS:
                break
            if PureWindowsPath(parent).anchor:
                raise ValueError(f"refused {parent!r}: the path must be relative")
            opened = _resolve_local(path.parent / parent)  # as the loader does
            path, name = _locate(self._root, os.path.normpath(
                os.path.join(os.path.dirname(name), parent)))
            if opened != path:  # a link before a '..' leads somewhere else
                raise ValueError(f"refused {parent!r}: it goes through a link")
        return load_profile(first)


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"$schema": "https://json-schema.org/draft/2020-12/schema",
                             "type": "object", "properties": properties,
                             "required": required or [], "additionalProperties": False}}
