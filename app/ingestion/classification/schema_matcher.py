"""Classification, code first: try each document-type model against the document.

External channel: unknown keys are pruned (and reported), then the model is validated.
Internal channel: strict, so `document_type` is required and unknown keys are errors.
"""

import types
import typing
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from app.schemas.documents import DOC_MODELS, INTERNAL_TYPES, DocBase

MIN_KEY_COVERAGE = 0.5  # at least half of the document's top-level keys must be known fields


def _model_in(annotation: Any) -> type[BaseModel] | None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    origin = typing.get_origin(annotation)
    if origin in (list, typing.Union, types.UnionType, typing.Annotated) or origin is not None:
        for arg in typing.get_args(annotation):
            found = _model_in(arg)
            if found:
                return found
    return None


def _field_keys(model: type[BaseModel]) -> dict[str, Any]:
    keys: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        keys[info.alias or name] = info.annotation
        keys.setdefault(name, info.annotation)
    return keys


def prune_unknown(model: type[BaseModel], data: Any, path: str = "") -> tuple[Any, list[str]]:
    """Drop keys the model does not define (recursively). Returns (pruned, removed paths)."""
    if not isinstance(data, dict):
        return data, []
    known = _field_keys(model)
    pruned: dict[str, Any] = {}
    removed: list[str] = []
    for key, value in data.items():
        child_path = f"{path}.{key}" if path else key
        if key not in known:
            removed.append(child_path)
            continue
        sub = _model_in(known[key])
        if sub is not None and isinstance(value, list):
            new_list = []
            for i, item in enumerate(value):
                p, r = prune_unknown(sub, item, f"{child_path}[{i}]")
                new_list.append(p)
                removed.extend(r)
            pruned[key] = new_list
        elif sub is not None and isinstance(value, dict):
            pruned[key], r = prune_unknown(sub, value, child_path)
            removed.extend(r)
        else:
            pruned[key] = value
    return pruned, removed


def _errors(exc: ValidationError, limit: int = 20) -> list[dict]:
    return [
        {"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"], "type": e["type"]}
        for e in exc.errors(include_url=False, include_input=False)[:limit]
    ]


@dataclass
class MatchResult:
    chosen_type: str | None
    instance: DocBase | None
    matched_types: list[str]
    removed_keys: list[str] = field(default_factory=list)
    attempts: dict[str, Any] = field(default_factory=dict)
    hint: str | None = None
    instances: dict[str, tuple[DocBase, list[str]]] = field(default_factory=dict)

    @property
    def ambiguous(self) -> bool:
        return self.chosen_type is None and len(self.matched_types) > 1

    def to_dict(self) -> dict:
        return {
            "chosen_type": self.chosen_type,
            "matched_types": self.matched_types,
            "removed_keys": self.removed_keys,
            "hint": self.hint,
            "attempts": self.attempts,
        }


def match_external(document: Any) -> MatchResult:
    hint = document.get("document_type") if isinstance(document, dict) else None
    hint = str(hint).strip().upper() if isinstance(hint, str) else None
    if not isinstance(document, dict) or not document:
        return MatchResult(None, None, [], hint=hint, attempts={"_": "not a JSON object"})

    top_keys = [k for k in document.keys() if k != "document_type"]
    successes: dict[str, tuple[DocBase, list[str]]] = {}
    attempts: dict[str, Any] = {}
    for doc_type, model in DOC_MODELS.items():
        pruned, removed = prune_unknown(model, document)
        known_top = [k for k in top_keys if k in pruned]
        coverage = len(known_top) / len(top_keys) if top_keys else 0.0
        try:
            instance = model.model_validate(pruned)
        except ValidationError as exc:
            attempts[doc_type] = {"valid": False, "coverage": round(coverage, 2), "error_count": exc.error_count()}
            continue
        if coverage < MIN_KEY_COVERAGE:
            attempts[doc_type] = {"valid": True, "coverage": round(coverage, 2), "rejected": "low key coverage"}
            continue
        attempts[doc_type] = {"valid": True, "coverage": round(coverage, 2)}
        successes[doc_type] = (instance, removed)

    matched = sorted(successes)
    chosen = None
    if hint and hint in successes:
        chosen = hint
    elif len(successes) == 1:
        chosen = matched[0]
    if chosen:
        instance, removed = successes[chosen]
        return MatchResult(chosen, instance, matched, removed, attempts, hint, successes)
    return MatchResult(None, None, matched, [], attempts, hint, successes)


def validate_internal(document: Any) -> tuple[str | None, DocBase | None, list[dict]]:
    """Strict validation for the ERP channel. Returns (type, instance, errors)."""
    if not isinstance(document, dict):
        return None, None, [{"loc": "$", "msg": "document must be a JSON object", "type": "type_error"}]
    doc_type = document.get("document_type")
    if not isinstance(doc_type, str) or not doc_type.strip():
        return None, None, [{"loc": "document_type", "msg": "document_type is required on the ERP channel",
                             "type": "missing"}]
    doc_type = doc_type.strip().upper()
    if doc_type not in INTERNAL_TYPES:
        return doc_type, None, [{
            "loc": "document_type",
            "msg": f"{doc_type} is not accepted on the ERP channel (accepted: {', '.join(sorted(INTERNAL_TYPES))})",
            "type": "value_error",
        }]
    try:
        return doc_type, DOC_MODELS[doc_type].model_validate(document), []
    except ValidationError as exc:
        return doc_type, None, _errors(exc)


def validation_errors(model: type[BaseModel], data: Any) -> list[dict]:
    try:
        model.model_validate(data)
        return []
    except ValidationError as exc:
        return _errors(exc)
