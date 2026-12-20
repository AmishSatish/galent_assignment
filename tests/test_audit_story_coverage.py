"""Every audit action the code writes has a plain-language sentence in the audit log screen."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORY = (ROOT / "app/web/static/audit_story.js").read_text()

PATTERNS = [
    r'\baction="([A-Z][A-Z0-9_]+)"',                      # audit.add(action="X")
    r'audit_action="([A-Z][A-Z0-9_]+)"',                  # cases._log(..., audit_action="X")
    r'\{"action": "([A-Z][A-Z0-9_]+)", "details"',        # pipeline step audits
    r'_audit\(s, inv, [\w.]+, "([A-Z][A-Z0-9_]+)"',       # invoice runner
    r'_llm_audit\(\w+, "([A-Z][A-Z0-9_]+)"\)',            # model calls
]
# Built with f-strings: every value they can take.
DYNAMIC = {
    "REVIEWER_": ["ROUTE", "HOLD", "ASK_AGENT_AGAIN"],
    "RISK_SIGNAL_": ["ACKNOWLEDGED", "DISMISSED"],
    "GUARDRAIL_REVIEW_": ["RELEASE", "REJECT"],
    "DUPLICATE_REVIEW_": ["NOT_DUPLICATE", "CONFIRM_DUPLICATE"],
}


def written_actions() -> set[str]:
    found = set()
    for f in (ROOT / "app").rglob("*.py"):
        src = f.read_text()
        for p in PATTERNS:
            found |= set(re.findall(p, src))
    for prefix, values in DYNAMIC.items():
        found |= {prefix + v for v in values}
    return found


def test_every_audit_action_has_a_sentence():
    handled = set(re.findall(r'case "([A-Z][A-Z0-9_]+)"', STORY))
    entity = re.compile(r"^[A-Z_]+_(CREATED|UPDATED)$")              # handled by the generic entity sentence
    missing = sorted(a for a in written_actions() if a not in handled and not entity.match(a))
    assert not missing, f"audit actions without a sentence in audit_story.js: {missing}"


def test_the_scan_finds_actions():
    acts = written_actions()
    assert {"INVOICE_MATCHED", "PO_CANDIDATES_FOUND", "GUARDRAIL_STAGE1", "PROPOSAL_APPROVED"} <= acts
