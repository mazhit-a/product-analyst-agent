"""Harness interface and configuration (``<profile>/harness/<name>.toml``)."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from analyst.budget import Prices

KINDS = ("question", "alert", "review", "followup")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
DEFAULT_TOOL_SET = [
    "db_query", "db_metric", "logs_search", "code_search", "code_read", "code_history",
    "memory_search", "memory_record",
]

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class HarnessConfigError(Exception):
    """Raised when a harness configuration is missing or invalid; names the file."""


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_iterations: int = Field(gt=0)
    max_cost_usd: float = Field(gt=0)


class HarnessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    version: str
    model: str = "claude-opus-5-5"
    # Server-side refusal fallback; None sends neither ``fallbacks`` nor its beta
    # (for models without fallback support, where the parameter is rejected).
    fallbacks: str | None = "default"
    effort: dict[str, Effort]
    limits: dict[str, Limits]
    capped_alert_limits: Limits
    capped_alert_effort: Effort = "low"
    prices: Prices = Field(default_factory=Prices)
    tool_set: list[str] = Field(default_factory=lambda: list(DEFAULT_TOOL_SET))
    prompt_variant: str = "default"

    @field_validator("fallbacks", mode="before")
    @classmethod
    def _fallbacks_off(cls, value):
        if value is None or value is False or (isinstance(value, str) and value.lower() in ("", "none", "off")):
            return None
        return value

    @model_validator(mode="after")
    def _all_kinds(self):
        # An empty table is allowed only for programmatic construction in tests.
        if self.effort or self.limits:
            for table, values in (("effort", self.effort), ("limits", self.limits)):
                missing = [k for k in KINDS if k not in values]
                if missing:
                    raise ValueError(f"{table} is missing kinds: {', '.join(missing)}")
        return self

    def select(self, kind: str, capped: bool) -> tuple[Limits, str]:
        """Limits and effort for a run. Capped runs (budget at the cap) use the reduced limits."""
        if kind not in KINDS:
            raise ValueError(f"unknown run kind {kind!r}; expected one of {', '.join(KINDS)}")
        if capped:
            return self.capped_alert_limits, self.capped_alert_effort
        return self.limits[kind], self.effort[kind]


def load_harness_config(profile_or_dir, name: str | None = None) -> HarnessConfig:
    """Load ``harness/<name>.toml`` of a profile (or ``<dir>/<name>.toml`` for a directory).

    ``name`` defaults to the profile's deployed configuration.
    """
    if isinstance(profile_or_dir, (str, Path)):
        directory = Path(profile_or_dir)
        name = name or "default"
    else:
        if profile_or_dir.root is None:
            raise HarnessConfigError("profile has no root directory")
        directory = profile_or_dir.root / "harness"
        name = name or profile_or_dir.harness.deployed
    path = directory / f"{name}.toml"
    label = f"harness/{path.name}"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise HarnessConfigError(f"{label}: file not found at {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise HarnessConfigError(f"{label}: invalid TOML: {exc}") from None
    try:
        return HarnessConfig.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{label}: field {'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}"
            for e in exc.errors()
        )
        raise HarnessConfigError(problems) from None


@dataclass(frozen=True)
class RunRequest:
    kind: str
    content: str
    history: Sequence[dict] = ()
    allow_issues: bool = False
    capped: bool = False


@dataclass
class RunResult:
    text: str
    cost_usd: float
    stopped_early: bool
    run_id: int
    tools_called: list[str] = field(default_factory=list)
    stop_reason: str | None = None


@runtime_checkable
class Harness(Protocol):
    def run(self, req: RunRequest) -> RunResult: ...
