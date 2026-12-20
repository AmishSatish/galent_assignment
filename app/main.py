import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.api.v1 import router as api_router
from app.db_migrations import apply_migrations
from app.ingestion.worker import worker
from app.invoicing.worker import invoice_worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

WEB_DIR = Path(__file__).resolve().parent / "web"
templates = Jinja2Templates(directory=WEB_DIR / "templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    applied = await apply_migrations()
    if applied:
        log.info("Applied migrations: %s", ", ".join(applied))
    await worker.start()
    await invoice_worker.start()
    try:
        yield
    finally:
        await invoice_worker.stop()
        await worker.stop()


app = FastAPI(
    title="Orvane Industrial - Invoice Exception Agent",
    version="0.3.0",
    description="Intake (guardrails, classification, deterministic writes), invoice matching, the exception "
                "agent and human approval, with a full audit trail.",
    lifespan=lifespan,
)
app.include_router(api_router)


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must re-check on every load (a cheap 304 when unchanged).

    Without a Cache-Control header browsers guess a lifetime and keep running old scripts after a change.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", RevalidatedStaticFiles(directory=WEB_DIR / "static"), name="static")


@app.get("/health", tags=["system"])
async def health():
    return {"status": "ok"}


PAGES = {
    "erp": ("erp_intake.html", "ERP"),
    "intake": ("external_intake.html", "External data"),
    "activity": ("activity.html", "Activity & audit log"),
    "review": ("review.html", "Review queue"),
}


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/activity")


@app.get("/overview", include_in_schema=False)
async def old_overview():
    return RedirectResponse("/activity")   # the overview's KPIs now head the Activity page


@app.get("/{page}", response_class=HTMLResponse, include_in_schema=False)
async def page(request: Request, page: str):
    if page not in PAGES:
        return HTMLResponse("Not found", status_code=404)
    template, title = PAGES[page]
    return templates.TemplateResponse(request, template, {"page": page, "title": title})
