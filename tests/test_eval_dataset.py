"""The evaluation dataset must stay internally consistent: every case names files that exist,
every file belongs to a case, and the counts in ground_truth.json are true."""

import json
from collections import Counter

from tests.conftest import DATASET

GROUND_TRUTH = json.loads((DATASET / "ground_truth.json").read_text(encoding="utf-8"))
CASES = GROUND_TRUTH["cases"]


def test_case_ids_are_unique():
    ids = [c["case_id"] for c in CASES]
    assert len(ids) == len(set(ids)) == 39


def test_counts_match_the_cases():
    assert dict(Counter(c["kind"] for c in CASES)) == GROUND_TRUTH["counts"]


def test_every_case_is_complete():
    for c in CASES:
        for key in ("title", "files", "expected", "why_it_is_tricky", "correct_human_decision"):
            assert c.get(key), f"{c['case_id']} has no {key}"


def test_every_case_file_exists_and_every_external_file_has_a_case():
    named = {f for c in CASES for f in c["files"]}
    for f in named:
        assert (DATASET / f).is_file(), f
    on_disk = {str(p.relative_to(DATASET)) for p in (DATASET / "external").rglob("*.json")}
    assert on_disk <= named, f"external files no case names: {sorted(on_disk - named)}"


def test_external_files_are_json_except_the_truncated_attack():
    for p in sorted((DATASET / "external").rglob("*.json")):
        if p.name.startswith("G13"):
            continue  # deliberately truncated JSON: must fail at intake
        json.loads(p.read_text(encoding="utf-8"))
