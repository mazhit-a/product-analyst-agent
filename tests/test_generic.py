import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(not os.environ.get("ANALYST_DENY_TERMS"), reason="ANALYST_DENY_TERMS not set")
def test_engine_contains_no_project_terms():
    terms = [t.strip().lower() for t in os.environ["ANALYST_DENY_TERMS"].split(",") if t.strip()]
    hits = []
    for top in ("analyst", "docs", "host", "examples"):
        base = ROOT / top
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            if not f.is_file() or "__pycache__" in f.parts:
                continue
            try:
                text = f.read_text(encoding="utf-8").lower()
            except UnicodeDecodeError:
                continue
            hits += [f"{f.relative_to(ROOT)}: {t}" for t in terms if t in text]
    assert not hits, hits
