"""Invoice cases: the proposal for each invoice and the reviewer's actions on it.

Nothing here changes money or supplier data except /approve, and only for the exact
proposal the reviewer saw (payload_hash) after every check passes again.
"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.records import HumanAction
from app.database import get_db
from app.invoicing import cases
from app.invoicing.worker import invoice_worker

router = APIRouter(tags=["invoices"])


class DecisionAction(HumanAction):
    decision_id: UUID


class ApproveAction(DecisionAction):
    payload_hash: str = Field(min_length=64, max_length=64)


class EmailAction(HumanAction):
    to: Literal["SUPPLIER", "BUYER", "SUPPLIER_MASTER"]
    subject: str = Field(min_length=3, max_length=500)
    body: str = Field(min_length=10, max_length=10000)


class RouteAction(HumanAction):
    to: Literal["BUYER", "SUPPLIER_MASTER"]


class LinkPOAction(HumanAction):
    po_number: str = Field(min_length=3, max_length=50)


async def _act(db: AsyncSession, invoice_id: UUID, fn, **kwargs) -> dict:
    try:
        inv = await fn(db, invoice_id, **kwargs)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except cases.StaleProposal as exc:
        invoice_worker.notify()
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc))
    await db.commit()
    if inv.processing_status == "PENDING":
        invoice_worker.notify()
    return await cases.case_detail(db, invoice_id)


@router.get("/invoice-cases")
async def list_cases(view: Literal["open", "processed"] = "open", db: AsyncSession = Depends(get_db)):
    if view == "processed":
        return {"cases": await cases.list_cases(db, processed=True)}
    return {"cases": await cases.list_cases(db), "counts": await cases.counts(db)}


@router.get("/invoice-cases/{invoice_id}")
async def case_detail(invoice_id: UUID, db: AsyncSession = Depends(get_db)):
    try:
        return await cases.case_detail(db, invoice_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc))


@router.post("/invoice-cases/{invoice_id}/approve")
async def approve(invoice_id: UUID, body: ApproveAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.approve, decision_id=body.decision_id, payload_hash=body.payload_hash,
                      reviewer=body.reviewer, note=body.note)


@router.post("/invoice-cases/{invoice_id}/reject")
async def reject(invoice_id: UUID, body: DecisionAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.reject, decision_id=body.decision_id, reviewer=body.reviewer, note=body.note)


@router.post("/invoice-cases/{invoice_id}/email")
async def send_email(invoice_id: UUID, body: EmailAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.send_email, to=body.to, subject=body.subject, body=body.body,
                      reviewer=body.reviewer, note=body.note)


@router.post("/invoice-cases/{invoice_id}/route")
async def route(invoice_id: UUID, body: RouteAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.route, to=body.to, reviewer=body.reviewer, note=body.note)


@router.post("/invoice-cases/{invoice_id}/reopen")
async def reopen(invoice_id: UUID, body: HumanAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.reopen, reviewer=body.reviewer, note=body.note)


@router.post("/invoice-cases/{invoice_id}/hold")
async def hold(invoice_id: UUID, body: HumanAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.hold, reviewer=body.reviewer, note=body.note)


@router.post("/invoice-cases/{invoice_id}/ask-agent")
async def ask_agent(invoice_id: UUID, body: HumanAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.ask_again, reviewer=body.reviewer, note=body.note)


@router.post("/invoice-cases/{invoice_id}/link-po")
async def link_po(invoice_id: UUID, body: LinkPOAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, invoice_id, cases.link_po, po_number=body.po_number, reviewer=body.reviewer, note=body.note)
