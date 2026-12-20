"""Step 1: parse uploaded JSON and split it into individual documents."""

import json
from dataclasses import dataclass
from typing import Any

# JSON allows no NaN/Infinity, but Python's parser accepts them and Postgres JSONB
# rejects them. We keep the document (so nothing is lost) and replace the constant
# with a marker that Layer A turns into a hard failure.
INVALID_NUMBER_MARKER = "__invalid_number__"


def _parse_constant(name: str) -> dict:
    return {INVALID_NUMBER_MARKER: name}


@dataclass
class ParsedFile:
    filename: str | None
    documents: list[Any]
    error: str | None = None
    raw_text: str | None = None


def parse_json_bytes(data: bytes, filename: str | None = None) -> ParsedFile:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ParsedFile(filename, [], error="File is not valid UTF-8 text",
                          raw_text=data[:20_000].decode("utf-8", errors="replace"))
    try:
        payload = json.loads(text, parse_constant=_parse_constant)
    except json.JSONDecodeError as exc:
        return ParsedFile(filename, [], error=f"Invalid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}",
                          raw_text=text[:20_000])
    return ParsedFile(filename, split_documents(payload))


def split_documents(payload: Any) -> list[Any]:
    """A file may hold one object, an array of objects, or {"documents": [...]}."""
    if isinstance(payload, list):
        return list(payload)
    if isinstance(payload, dict) and set(payload.keys()) == {"documents"} and isinstance(payload["documents"], list):
        return list(payload["documents"])
    return [payload]
