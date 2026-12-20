from fastapi import APIRouter

from app.api.v1 import intake, invoices, overview, records, templates

router = APIRouter(prefix="/api/v1")
router.include_router(intake.router)
router.include_router(records.router)
router.include_router(overview.router)
router.include_router(templates.router)
router.include_router(invoices.router)
