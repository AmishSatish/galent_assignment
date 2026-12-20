"""Overview numbers, the incoming-records feed, and the bulk re-run of records an AI error held."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.records import HumanAction
from app.database import get_db
from app.ingestion.worker import worker
from app.repositories import overview as overview_repo, review as review_repo

router = APIRouter(tags=["overview"])


@router.get("/overview")
async def overview(hours: int = Query(24, ge=1, le=168), db: AsyncSession = Depends(get_db)):
    return await overview_repo.overview(db, hours)


@router.get("/overview/incoming")
async def incoming(limit: int = Query(15, ge=1, le=100),
                   channel: str | None = Query(None, pattern="^(INTERNAL|EXTERNAL)$"),
                   problems: bool = False, type: str | None = None, problem: str | None = None,
                   db: AsyncSession = Depends(get_db)):
    return {"items": await overview_repo.incoming(db, limit=limit, channel=channel, problems_only=problems,
                                                  record_type=type, problem=problem)}


@router.post("/overview/reprocess-ai-failures")
async def reprocess_ai_failures(body: HumanAction, db: AsyncSession = Depends(get_db)):
    """Send every record that an AI call error held back through the pipeline. This calls the models
    again, so it spends API credit; the screen asks the person to confirm with the estimate first."""
    ids = await overview_repo.ai_failed_record_ids(db)
    if not ids:
        raise HTTPException(409, "No records are held because of a failed AI call")
    done, skipped = 0, []
    for rid in ids:
        try:
            await review_repo.reprocess(db, rid, reviewer=body.reviewer, note=body.note)
            done += 1
        except ValueError as exc:
            skipped.append({"record_id": str(rid), "reason": str(exc)})
    await db.commit()
    if done:
        worker.notify()
    return {"requeued": done, "skipped": skipped}
