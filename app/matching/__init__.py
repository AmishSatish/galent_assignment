"""Deterministic invoice matching (Phase 2). Code decides; the agent only explains exceptions."""

from app.matching.checks import MatchResult, run_checks
from app.matching.loader import load_snapshot

__all__ = ["MatchResult", "run_checks", "load_snapshot"]
