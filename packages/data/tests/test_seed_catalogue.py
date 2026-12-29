"""The P1 seed catalogue (docs/qa/SEED_CATALOGUE.md, D-038) names only tests that exist in the files named beside
them, and accounts for every hardening test, so the catalogue criterion 2 is judged against cannot drift from the
suite."""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CATALOGUE = REPO / "docs" / "qa" / "SEED_CATALOGUE.md"
TEST_DIRS = (REPO / "packages" / "data" / "tests", REPO / "packages" / "core" / "tests")
ROW = re.compile(r"`(test_[a-z0-9_]+)` \(`(test_[a-z0-9_]+\.py)`\)")


def _tests_in(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    }


def _part(heading: str, following: str | None) -> str:
    text = CATALOGUE.read_text().split(f"## {heading}", 1)[1]
    return text.split(f"## {following}", 1)[0] if following else text


def _rows(text: str) -> list[tuple[str, str]]:
    return ROW.findall(text)


def test_every_catalogued_test_exists_in_the_file_named() -> None:
    files = {p.name: p for d in TEST_DIRS for p in d.glob("test_*.py")}
    rows = _rows(CATALOGUE.read_text())
    assert rows, "the catalogue lists no tests"
    missing = [(name, file) for name, file in rows if file not in files or name not in _tests_in(files[file])]
    assert not missing, missing


def test_every_hardening_test_is_in_exactly_one_part() -> None:
    caught = {n for n, _ in _rows(_part("Caught", "Stated limits"))}
    limits = {n for n, _ in _rows(_part("Stated limits", "Supporting tests"))}
    support = {n for n, _ in _rows(_part("Supporting tests", None))}
    assert not caught & limits
    assert not caught & support
    assert not limits & support
    hardening = _tests_in(REPO / "packages" / "data" / "tests" / "test_hardening.py")
    assert not hardening - (caught | limits | support), sorted(hardening - (caught | limits | support))


def test_the_catalogue_states_its_limits() -> None:
    limits = _part("Stated limits", "Supporting tests")
    for source in ("SEC EDGAR", "CFTC", "Treasury", "Kraken", "EIA, FRED and Twelve Data", "Across sources"):
        assert f"### {source}" in limits, source
