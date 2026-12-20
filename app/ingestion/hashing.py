"""Step 2: canonical content hash.

The channel is part of the hash: duplicates are only detected within a channel, so an
outside copy of an ERP document can neither block the real one nor reveal that it exists.
"""

import hashlib
import json
import unicodedata
from typing import Any


def _normalise(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalise(v) for v in value]
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value).strip()
    return value


def canonical_json(document: Any) -> str:
    """Sorted keys, no formatting whitespace, NFC strings without edge whitespace."""
    return json.dumps(_normalise(document), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(document: Any, channel: str) -> str:
    data = f"{channel.upper()}\n{canonical_json(document)}".encode("utf-8")
    return hashlib.sha256(data).hexdigest()
