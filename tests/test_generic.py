import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Everything shipped or documented; tests/ is excluded (it may name terms to check).
SCAN_DIRS = ("analyst", "docs", "host", "examples", "deploy")
SCAN_FILES = ("README.md", "Dockerfile", ".env.example", "pyproject.toml", "constraints.txt")


def _files():
    for top in SCAN_DIRS:
        base = ROOT / top
        if base.is_dir():
            yield from (f for f in base.rglob("*")
                        if f.is_file() and "__pycache__" not in f.parts)
    for name in SCAN_FILES:
        if (ROOT / name).is_file():
            yield ROOT / name


def term_re(term: str) -> re.Pattern:
    return re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)


def find_terms(terms: list[str]) -> list[str]:
    patterns = [(t, term_re(t)) for t in terms]
    hits = []
    for f in _files():
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        hits += [f"{f.relative_to(ROOT)}: {t}" for t, rx in patterns if rx.search(text)]
    return hits


@pytest.mark.skipif(not os.environ.get("ANALYST_DENY_TERMS"), reason="ANALYST_DENY_TERMS not set")
def test_engine_contains_no_project_terms():
    terms = [t.strip() for t in os.environ["ANALYST_DENY_TERMS"].split(",") if t.strip()]
    hits = find_terms(terms)
    assert not hits, hits


def test_term_scan_uses_word_boundaries_and_covers_root_files():
    # Whole words only, case-insensitively: "specs" does not contain the term "pecs".
    assert term_re("pecs").search("task specs") is None
    assert term_re("pecs").search("the PECS app") and term_re("a_b").search("x a_b y")
    assert any(h.startswith("Dockerfile:") for h in find_terms(["HEALTHCHECK"]))
    assert any(h.startswith("pyproject.toml:") for h in find_terms(["setuptools"]))
    assert any(h.startswith("deploy/") for h in find_terms(["services"]))
    assert not any(h.startswith("tests/") for h in find_terms(["pytest"]))
