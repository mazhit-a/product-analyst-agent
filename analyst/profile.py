"""Company profile: schema and loader for ``profile.toml`` plus its text files."""

import os
import re
import tomllib
import warnings
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class ProfileError(Exception):
    """Raised when a profile file is missing or invalid; names file and field."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


with warnings.catch_warnings():
    # "schema" is the natural TOML key; it shadows a deprecated BaseModel method.
    warnings.simplefilter("ignore", UserWarning)

    class DbConfig(_Section):
        schema: str
        internal_filter: str = "TRUE"
        extra_internal_ids: list[str] = []


class PrivacyConfig(_Section):
    sensitive_groups: dict[str, int] = {}
    extra_patterns: list[str] = []
    deny_terms: list[str] = []

    @field_validator("extra_patterns")
    @classmethod
    def _compile_patterns(cls, patterns: list[str]) -> list[str]:
        for i, pattern in enumerate(patterns):
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"item {i}: invalid regular expression {pattern!r}: {exc}") from None
        return patterns


class LogsConfig(_Section):
    containers: list[str] = []


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def env_refs(text: str) -> list[str]:
    """Names of the ``${NAME}`` references in ``text``."""
    return _ENV_REF.findall(text)


def expand_env(text: str) -> str:
    """Replace ``${NAME}`` references from the environment; KeyError names a missing one."""

    def sub(m: "re.Match[str]") -> str:
        value = os.environ.get(m.group(1))
        if value is None:
            raise KeyError(f"environment variable {m.group(1)} is not set")
        return value

    return _ENV_REF.sub(sub, text)


class RepoConfig(_Section):
    name: str
    # May reference environment variables as ``${NAME}`` (a token kept out of
    # profile.toml); expanded only when git runs, never logged.
    url: str


class GithubConfig(_Section):
    repos: list[str] = []
    default_repo: str = ""


class ScheduleConfig(_Section):
    monitor_interval_min: int = 5
    review_weekday: int = 0
    review_hour: int = 9
    review_minute: int = 0
    followup_hour: int = 10
    followup_minute: int = 0


class BudgetConfig(_Section):
    monthly_usd: float = 100.0
    warn_ratio: float = 0.8


class HarnessConfig(_Section):
    deployed: str = "default"


class Profile(_Section):
    name: str
    language: str = "en"
    timezone: str = "UTC"
    db: DbConfig
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    logs: LogsConfig = Field(default_factory=LogsConfig)
    repos: list[RepoConfig] = []
    github: GithubConfig = Field(default_factory=GithubConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    harness: HarnessConfig = Field(default_factory=HarnessConfig)
    prompt_files: dict[str, str] = {}
    metrics_md: str = ""
    root: Path | None = None


def _field_path(loc: tuple) -> str:
    return ".".join(str(p) for p in loc)


def load_profile(path: Path) -> Profile:
    path = Path(path)
    toml_path = path / "profile.toml"
    try:
        raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProfileError(f"profile.toml: file not found at {toml_path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"profile.toml: invalid TOML: {exc}") from None
    for reserved in ("prompt_files", "metrics_md", "root"):
        if reserved in raw:
            raise ProfileError(
                f"profile.toml: field {reserved}: loaded from files, not set in TOML"
            )
    prompt_dir = path / "prompt"
    raw["prompt_files"] = (
        {f.name: f.read_text(encoding="utf-8") for f in sorted(prompt_dir.glob("*.md"))}
        if prompt_dir.is_dir()
        else {}
    )
    metrics = path / "metrics.md"
    raw["metrics_md"] = metrics.read_text(encoding="utf-8") if metrics.is_file() else ""
    raw["root"] = path
    try:
        return Profile.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"profile.toml: field {_field_path(e['loc'])}: {e['msg']}"
            for e in exc.errors()
        )
        raise ProfileError(problems) from None
