"""The P1 seed catalogue (docs/qa/SEED_CATALOGUE.md, D-038) names only tests that exist, and lists every hardening
test, so the catalogue criterion 2 is judged against cannot drift from the suite."""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CATALOGUE = REPO / "docs" / "qa" / "SEED_CATALOGUE.md"
TEST_DIRS = (REPO / "packages" / "data" / "tests", REPO / "packages" / "core" / "tests")


def _tests_in(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    }


def _caught_section() -> str:
    text = CATALOGUE.read_text()
    return text.split("## Caught", 1)[1].split("## Stated limits", 1)[0]


def test_every_catalogued_test_exists() -> None:
    defined = {name for d in TEST_DIRS for p in d.glob("test_*.py") for name in _tests_in(p)}
    listed = set(re.findall(r"`(test_[a-z0-9_]+)`", _caught_section()))
    assert listed, "the catalogue lists no tests"
    assert not listed - defined, sorted(listed - defined)


def test_every_hardening_test_is_catalogued() -> None:
    listed = set(re.findall(r"`(test_[a-z0-9_]+)`", _caught_section()))
    hardening = _tests_in(REPO / "packages" / "data" / "tests" / "test_hardening.py")
    assert not hardening - listed, sorted(hardening - listed)


def test_the_catalogue_states_its_limits() -> None:
    limits = CATALOGUE.read_text().split("## Stated limits", 1)[1]
    for source in ("SEC EDGAR", "CFTC", "Treasury", "Kraken", "EIA, FRED and Twelve Data"):
        assert f"### {source}" in limits, source
