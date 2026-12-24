"""Tests the tests: the good build must pass and every broken build must be caught."""
from __future__ import annotations

from pathlib import Path

from .loader import Holdouts
from .scorecard import run_suite


def check(holdouts: Holdouts, good: Path, seed: int, *, seal: bool | None = None, at_once: int | None = None) -> dict:
    good_card = run_suite(holdouts, good, build_label="good", seed=seed, seal=seal, at_once=at_once)
    report: dict = {
        "good": {"ok": all(s == "met" for s in good_card.criteria.values()), "criteria": good_card.criteria},
        "broken": [],
    }
    error = "error" in good_card.criteria.values()
    for broken in holdouts.manifest.broken_builds:
        card = run_suite(holdouts, holdouts.root / broken.path, build_label=broken.name, seed=seed, seal=seal,
                         at_once=at_once)
        error = error or "error" in card.criteria.values()
        report["broken"].append({
            "name": broken.name,
            "must_fail": broken.must_fail,
            "caught": all(card.criteria[c] == "not_met" for c in broken.must_fail),
            "criteria": card.criteria,
        })
    report["error"] = error
    report["ok"] = not error and report["good"]["ok"] and all(b["caught"] for b in report["broken"])
    return report
