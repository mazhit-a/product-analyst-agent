"""Company profile: schema and loader for ``profile.toml`` plus its text files."""

import tomllib
import warnings
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError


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


class LogsConfig(_Section):
    containers: list[str] = []


class RepoConfig(_Section):
    name: str
    url: str


class GithubConfig(_Section):
    repos: list[str] = []
    default_repo: str = ""


class ScheduleConfig(_Section):
    monitor_interval_min: int = 5
    review_weekday: int = 0
    review_hour: int = 9
    followup_hour: int = 10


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
