import os
from pathlib import Path

import pytest

from analyst.profile import load_profile

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def demo_profile():
    return load_profile(ROOT / "examples" / "demo-profile")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("ANALYST_TEST_DATABASE_URL"):
        return
    skip = pytest.mark.skip(reason="ANALYST_TEST_DATABASE_URL is not set")
    for item in items:
        if "needs_db" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def db_url():
    return os.environ["ANALYST_TEST_DATABASE_URL"]
