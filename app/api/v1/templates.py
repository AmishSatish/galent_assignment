"""Document templates for the intake screens.

Each template is one business event (e.g. "New supplier") with every document it needs, plus what it
refers to that must already exist, and the caveats to show on screen. Files live in
app/web/doc_templates/<channel>/*.json and are checked against the document schemas by a test.
They are read on each request (a few KB), so an edited file shows at once.
"""

import json
from pathlib import Path

from fastapi import APIRouter, Query

router = APIRouter(tags=["templates"])

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "web" / "doc_templates"
FOLDER = {"INTERNAL": "erp", "EXTERNAL": "external"}


def load_templates(channel: str) -> list[dict]:
    folder = TEMPLATES_DIR / FOLDER[channel]
    if not folder.is_dir():
        return []
    items = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
    return sorted(items, key=lambda t: t.get("order", 99))


@router.get("/templates")
async def list_templates(channel: str = Query(..., pattern="^(INTERNAL|EXTERNAL)$")):
    return {"channel": channel, "templates": load_templates(channel)}
