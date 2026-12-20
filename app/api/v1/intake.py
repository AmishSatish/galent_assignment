"""Intake endpoints. The channel is fixed by the URL; nothing in the JSON can change it."""

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from app.config import settings
from app.ingestion.intake import UploadedFile, ingest
from app.ingestion.worker import worker

router = APIRouter(tags=["intake"])


async def _read_files(files: list[UploadFile]) -> list[UploadedFile]:
    if not files:
        raise HTTPException(400, "No files uploaded")
    if len(files) > settings.max_files_per_request:
        raise HTTPException(413, f"Too many files: {len(files)} (limit {settings.max_files_per_request})")
    out, total = [], 0
    for f in files:
        data = await f.read(settings.max_request_bytes + 1)
        total += len(data)
        if total > settings.max_request_bytes:
            raise HTTPException(413, f"Request too large (limit {settings.max_request_bytes} bytes)")
        out.append(UploadedFile(filename=f.filename, data=data))
    return out


async def _read_body(request: Request) -> list[UploadedFile]:
    length = request.headers.get("content-length")
    if length and int(length) > settings.max_request_bytes:
        raise HTTPException(413, f"Request too large (limit {settings.max_request_bytes} bytes)")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > settings.max_request_bytes:
            raise HTTPException(413, f"Request too large (limit {settings.max_request_bytes} bytes)")
    if not body.strip():
        raise HTTPException(400, "Empty body")
    return [UploadedFile(filename=request.headers.get("x-filename") or "(request body)", data=body)]


async def _ingest(files: list[UploadedFile], channel: str) -> dict:
    result = await ingest(files, channel)
    worker.notify()
    return result


@router.post("/intake/files", status_code=202, summary="External data: upload JSON files (invoices, emails, anything)")
async def external_files(files: list[UploadFile] = File(...)):
    return await _ingest(await _read_files(files), "EXTERNAL")


@router.post("/intake/json", status_code=202, summary="External data: raw JSON body")
async def external_json(request: Request):
    return await _ingest(await _read_body(request), "EXTERNAL")


@router.post("/internal/intake/files", status_code=202, summary="ERP: upload JSON files (strict schema)")
async def internal_files(files: list[UploadFile] = File(...)):
    return await _ingest(await _read_files(files), "INTERNAL")


@router.post("/internal/intake/json", status_code=202, summary="ERP: raw JSON body (strict schema)")
async def internal_json(request: Request):
    return await _ingest(await _read_body(request), "INTERNAL")
