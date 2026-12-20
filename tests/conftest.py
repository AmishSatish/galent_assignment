import json
import os
from pathlib import Path

import pytest

# Settings need a DATABASE_URL; unit tests never connect.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")

# Unit tests read their documents from the evaluation dataset, so the tests and the eval
# share one set of realistic, synthetic documents.
DATASET = Path(__file__).resolve().parent.parent / "eval" / "datasets" / "orvane25"
ERP_DIR = DATASET / "erp"
EXTERNAL_DIR = DATASET / "external"


def load_case(rel: str):
    """Load one external document by its path under eval/datasets/orvane25/external."""
    return json.loads((EXTERNAL_DIR / rel).read_text(encoding="utf-8"))


def erp_documents(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else data.get("documents", [data])


@pytest.fixture
def clean_invoice():
    """C01: a clean two-line invoice for PO-2026-4101, total 119,888.00."""
    return load_case("2_invoices/C01__invoice.json")
