"""Intake: parse, split, hash, and insert. Nothing is lost after this point.

The channel comes only from the endpoint; any "source" field inside the JSON is ignored.
"""

import hashlib
import uuid
from dataclasses import dataclass

from app.database import AsyncSessionLocal
from app.ingestion.hashing import content_hash
from app.ingestion.splitter import parse_json_bytes
from app.repositories import audit, records as records_repo
from app.schemas.documents import DEFAULT_PRIORITY, TYPE_PRIORITY


@dataclass
class UploadedFile:
    filename: str | None
    data: bytes


def _priority(document) -> int:
    hint = document.get("document_type") if isinstance(document, dict) else None
    return TYPE_PRIORITY.get(str(hint).upper(), DEFAULT_PRIORITY) if isinstance(hint, str) else DEFAULT_PRIORITY


async def ingest(files: list[UploadedFile], channel: str) -> dict:
    batch_id = uuid.uuid4()
    results = []
    accepted = duplicates = rejected = 0
    async with AsyncSessionLocal() as s:
        for f in files:
            parsed = parse_json_bytes(f.data, f.filename)
            entry = {"filename": f.filename, "documents": [], "error": parsed.error}
            if parsed.error:
                # Unparseable input is still stored (as text) so an admin can audit it.
                raw = {"_unparsed_text": parsed.raw_text, "_parse_error": parsed.error}
                digest = hashlib.sha256(f"{channel}\nUNPARSED\n".encode() + f.data).hexdigest()
                trace = uuid.uuid4().hex
                rid, created = await records_repo.insert_record(
                    s, raw_payload=raw, content_hash=digest, channel=channel, batch_id=batch_id,
                    source_filename=f.filename, trace_id=trace, priority=DEFAULT_PRIORITY,
                    processing_status="REJECTED", guardrail_status="FAILED",
                    remarks=f"Rejected at intake: {parsed.error}",
                    guardrail_details={"decision": {"decision": "REJECT", "decided_by": "INTAKE",
                                                    "reason": parsed.error}},
                )
                audit.add(s, action="INTAKE_REJECTED" if created else "DUPLICATE_SUBMISSION", record_id=rid,
                          trace_id=trace, details={"filename": f.filename, "error": parsed.error,
                                                   "batch_id": str(batch_id), "channel": channel})
                entry["documents"].append({"index": 0, "record_id": str(rid),
                                           "status": "REJECTED" if created else "DUPLICATE",
                                           "duplicate_of": None if created else str(rid)})
                rejected += created
                duplicates += not created
                results.append(entry)
                continue

            for i, document in enumerate(parsed.documents):
                digest = content_hash(document, channel)
                trace = uuid.uuid4().hex
                rid, created = await records_repo.insert_record(
                    s, raw_payload=document, content_hash=digest, channel=channel, batch_id=batch_id,
                    source_filename=f.filename, trace_id=trace, priority=_priority(document),
                )
                if created:
                    accepted += 1
                    audit.add(s, action="INTAKE_RECEIVED", record_id=rid, trace_id=trace,
                              details={"filename": f.filename, "index": i, "batch_id": str(batch_id),
                                       "channel": channel, "content_hash": digest})
                    entry["documents"].append({"index": i, "record_id": str(rid), "status": "ACCEPTED"})
                else:
                    duplicates += 1
                    # Logged against the original record; no new row.
                    audit.add(s, action="DUPLICATE_SUBMISSION", record_id=rid,
                              details={"filename": f.filename, "index": i, "batch_id": str(batch_id),
                                       "channel": channel, "content_hash": digest})
                    entry["documents"].append({"index": i, "record_id": str(rid), "status": "DUPLICATE",
                                               "duplicate_of": str(rid)})
            results.append(entry)
        await s.commit()
    return {"batch_id": str(batch_id), "channel": channel, "files": results,
            "totals": {"files": len(files), "accepted": accepted, "duplicates": duplicates, "rejected": rejected}}
