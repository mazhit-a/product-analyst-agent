"""Deployment settings read from ANALYST_* environment variables."""

from pathlib import Path
from typing import Annotated

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ANALYST_", env_file=".env", extra="ignore"
    )

    profile_dir: Path = Path("/profile")
    database_url: str = ""
    anthropic_api_key: str = ""
    eval_anthropic_api_key: str | None = None
    # Admin connection used only by evals to create disposable schema copies.
    eval_admin_database_url: str = ""
    # Spend cap for one eval run in the eval-only ledger; unset means unlimited.
    eval_budget_usd: float | None = None
    telegram_token: str = ""
    chat_ids: Annotated[list[int], NoDecode] = []
    allowed_user_ids: Annotated[list[int], NoDecode] = []
    # Set by ANALYST_ALLOWED_USER_IDS=*: every member of an allowed chat may talk to the agent.
    allow_any_user: bool = False
    github_token: str = ""
    repos_dir: Path = Path("/repos")
    logs_dir: Path = Path("/logs")
    data_dir: Path = Path("/data")

    @model_validator(mode="before")
    @classmethod
    def _any_user(cls, data):
        if isinstance(data, dict):
            for key in ("allowed_user_ids", "ANALYST_ALLOWED_USER_IDS"):
                if isinstance(data.get(key), str) and data[key].strip() == "*":
                    data = {k: v for k, v in data.items() if k != key}
                    data["allow_any_user"] = True
        return data

    @field_validator("chat_ids", "allowed_user_ids", mode="before")
    @classmethod
    def _split_ints(cls, value):
        if isinstance(value, str):
            return [int(p) for p in value.replace(";", ",").split(",") if p.strip()]
        return value
