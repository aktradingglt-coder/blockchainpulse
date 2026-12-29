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


def test_every_test_of_a_catalogued_file_is_in_exactly_one_part() -> None:
    """Every test in each file the catalogue names (test_hardening.py among them) is listed once, so a new test in
    any of them cannot go uncatalogued."""
    caught = set(_rows(_part("Caught", "Stated limits")))
    limits = set(_rows(_part("Stated limits", "Supporting tests")))
    support = set(_rows(_part("Supporting tests", None)))
    assert not caught & limits
    assert not caught & support
    assert not limits & support
    listed = caught | limits | support
    files = {p.name: p for d in TEST_DIRS for p in d.glob("test_*.py")}
    named = {file for _, file in listed} | {"test_hardening.py"}
    missing = sorted((name, file) for file in named for name in _tests_in(files[file]) if (name, file) not in listed)
    assert not missing, missing


#: Each stated-limit heading of the catalogue and the D-039 paragraph that records its evidence.
LIMIT_SOURCES = {
    "SEC EDGAR": "*SEC EDGAR.*",
    "CFTC": "*CFTC Commitments of Traders.*",
    "Treasury": "*Treasury yield curve.*",
    "Kraken": "*Kraken Futures.*",
    "EIA, FRED and Twelve Data": "*EIA, FRED and Twelve Data*",
    "Any weekly or daily series": "*Any weekly or daily series.*",
    "Across sources": "*Across sources.*",
}


def test_the_catalogue_states_its_limits_and_d039_records_each() -> None:
    limits = _part("Stated limits", "Supporting tests")
    decisions = (REPO / "DECISIONS.md").read_text()
    d039 = decisions.split("### D-039", 1)[1].split("\n### D-", 1)[0]
    headings = set(re.findall(r"^### (.+)$", limits, flags=re.MULTILINE)) - {"Seeds that are flagged while served"}
    assert {h.split(" (", 1)[0] for h in headings} == set(LIMIT_SOURCES)
    for paragraph in LIMIT_SOURCES.values():
        assert paragraph in d039, paragraph
