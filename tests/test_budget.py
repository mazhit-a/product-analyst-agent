from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from analyst.budget import Budget, Prices
from analyst.memory import Memory
from analyst.runs import RunRecorder


def Usage(**kw):
    return SimpleNamespace(**kw)


NOW = datetime(2026, 3, 10, 12, tzinfo=UTC)


def make(tmp_path, demo_profile, monthly=25.0, ratio=0.8):
    p = demo_profile.model_copy(
        update={"budget": demo_profile.budget.model_copy(
            update={"monthly_usd": monthly, "warn_ratio": ratio})})
    return Budget(tmp_path / "a.db", p)


@pytest.fixture
def budget(tmp_path, demo_profile):
    return make(tmp_path, demo_profile)


def rec(b, dollars, now=NOW):
    # output tokens at $20/MTok
    return b.record(Usage(output_tokens=int(dollars / 20 * 1_000_000)), 1, now)


def test_cost_of_usage(budget):
    u = Usage(input_tokens=1_000_000, output_tokens=100_000,
              cache_read_input_tokens=1_000_000, cache_creation_input_tokens=0)
    assert budget.cost_of(u) == pytest.approx(4.0 + 2.0 + 0.2)


def test_cost_of_missing_and_none_fields(budget):
    assert budget.cost_of(Usage(input_tokens=1_000_000,
                                cache_creation_input_tokens=None)) == pytest.approx(4.0)
    assert budget.cost_of(Usage()) == 0.0
    assert budget.cost_of(Usage(cache_creation_input_tokens=1_000_000)) == pytest.approx(8.0)


def test_custom_prices(tmp_path, demo_profile):
    b = Budget(tmp_path / "a.db", demo_profile, Prices(input=1.0))
    assert b.cost_of(Usage(input_tokens=1_000_000)) == pytest.approx(1.0)


def test_warns_once_at_ratio_and_caps(budget):
    rec(budget, 19.99)
    assert not budget.should_warn(NOW)
    rec(budget, 0.02)
    assert budget.should_warn(NOW) and not budget.should_warn(NOW)
    assert budget.mode(NOW) == "normal"
    rec(budget, 5.0)
    assert budget.mode(NOW) == "capped"
    nxt = datetime(2026, 4, 1, tzinfo=UTC)
    assert budget.mode(nxt) == "normal"
    assert not budget.should_warn(nxt)


def test_warning_persists_across_instances(tmp_path, demo_profile):
    b1 = make(tmp_path, demo_profile)
    rec(b1, 21)
    assert b1.should_warn(NOW)
    assert not make(tmp_path, demo_profile).should_warn(NOW)


def test_warns_again_next_month(budget):
    rec(budget, 21)
    assert budget.should_warn(NOW)
    nxt = datetime(2026, 4, 2, tzinfo=UTC)
    rec(budget, 21, nxt)
    assert budget.should_warn(nxt)


def test_months_are_utc_calendar_months(budget):
    rec(budget, 1, datetime(2026, 3, 31, 23, 59, tzinfo=UTC))
    rec(budget, 2, datetime(2026, 4, 1, 0, 0, tzinfo=UTC))
    assert budget.spent("2026-03") == pytest.approx(1.0)
    assert budget.spent("2026-04") == pytest.approx(2.0)
    assert budget.spent(datetime(2026, 4, 15, tzinfo=UTC)) == pytest.approx(2.0)


def test_shared_file_with_memory_and_runs(tmp_path, demo_profile):
    path = tmp_path / "a.db"
    Memory(path)
    RunRecorder(path)
    b = Budget(path, demo_profile)
    rec(b, 1)
    Memory(path).add_finding("k", "s", "e")
    assert b.spent("2026-03") == pytest.approx(1.0)


HAIKU = Prices(input=0.10, output=0.50, cache_read=0.01, cache_write=0.20,
               long_prompt_threshold=100_000,
               long=Prices(input=0.50, output=2.50, cache_read=0.05, cache_write=1.00))


def test_tiered_prices_short_and_long(budget):
    short = Usage(input_tokens=40_000, output_tokens=1_000_000,
                  cache_read_input_tokens=5_000, cache_creation_input_tokens=5_000)
    long = Usage(input_tokens=140_000, output_tokens=1_000_000,
                 cache_read_input_tokens=5_000, cache_creation_input_tokens=5_000)
    assert budget.cost_of(short, HAIKU) == pytest.approx(
        (40_000 * 0.10 + 1_000_000 * 0.50 + 5_000 * 0.01 + 5_000 * 0.20) / 1e6)
    assert budget.cost_of(long, HAIKU) == pytest.approx(
        (140_000 * 0.50 + 1_000_000 * 2.50 + 5_000 * 0.05 + 5_000 * 1.00) / 1e6)


def test_tier_threshold_is_inclusive(budget):
    at = Usage(input_tokens=100_000)
    assert budget.cost_of(at, HAIKU) == pytest.approx(100_000 * 0.10 / 1e6)
    over = Usage(input_tokens=99_000, cache_read_input_tokens=2_000)
    assert budget.cost_of(over, HAIKU) == pytest.approx((99_000 * 0.50 + 2_000 * 0.05) / 1e6)


def test_record_with_explicit_prices(tmp_path, demo_profile):
    b = Budget(tmp_path / "b.db", demo_profile)
    cost = b.record(Usage(input_tokens=50_000), 1, NOW, prices=HAIKU)
    assert cost == pytest.approx(50_000 * 0.10 / 1e6)
    assert b.spent(NOW) == pytest.approx(cost)
    assert Prices().long is None and Prices().long_prompt_threshold is None
