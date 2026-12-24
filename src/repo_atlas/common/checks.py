"""Checks of data from JSON files. Each raises ``ValueError`` with a message for the user."""

from __future__ import annotations

import json
from collections.abc import Iterable

SENTENCE_CHARS = 200
SUBJECT_CHARS = 60
_NAME_WORDS = 3


def as_object(value: object, where: str, allowed: Iterable[str] | None = None) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a JSON object")
    unknown = set() if allowed is None else set(value) - set(allowed)
    if unknown:
        raise ValueError(f"{where} has unknown keys: {', '.join(sorted(map(repr, unknown)))}")
    return value


def as_list(value: object, where: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{where} must be a list")
    return value


def as_text(value: object, where: str, max_chars: int | None = None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a non-empty string")
    if max_chars is not None and len(value) > max_chars:
        raise ValueError(f"{where} has more than {max_chars} characters")
    if not value.isprintable():
        raise ValueError(f"{where} contains characters that cannot be printed: {value!r}")
    return value


def optional_text(data: dict, key: str, where: str, max_chars: int) -> str:
    """The text at ``key``, which may be missing or empty."""
    if data.get(key, "") == "":
        return ""
    return as_text(data[key], f"{key} of {where}", max_chars)


def as_name(value: object, where: str, max_chars: int | None = None) -> str:
    name = as_text(value, where, max_chars)
    if len(name.split()) > _NAME_WORDS:
        raise ValueError(f"{where} has more than {_NAME_WORDS} words: {name!r}")
    return name


def check_choice(key: str, value: object, choices: tuple[str, ...], also: str = "") -> None:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"unknown {key} {value!r}; valid: {', '.join(choices)}{also}")


def check_positive(name: str, value: object) -> None:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer: {value!r}")


def json_copy(value: object, where: str) -> dict:
    """A deep copy of a dict, as it would be after saving and loading it."""
    try:
        return json.loads(json.dumps(as_object(value, where), allow_nan=False))
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError(f"{where} is not valid JSON data: {error}") from error
