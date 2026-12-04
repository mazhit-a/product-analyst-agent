import shutil
from pathlib import Path

import pytest

from analyst.profile import ProfileError, load_profile
from analyst.settings import Settings

DEMO = Path(__file__).resolve().parent.parent / "examples" / "demo-profile"


def test_demo_profile_loads():
    p = load_profile(DEMO)
    assert p.db.schema == "analyst_demo"
    assert p.privacy.sensitive_groups == {"workspaces": 5}
    assert p.github.repos == ["acme/notes"]
    assert "product.md" in p.prompt_files and p.metrics_md


def test_profile_validation_errors_are_specific(tmp_path):
    shutil.copytree(DEMO, tmp_path / "p")
    f = tmp_path / "p" / "profile.toml"
    f.write_text(f.read_text().replace("monthly_usd = 50.0", 'monthly_usd = "x"'))
    with pytest.raises(ProfileError) as e:
        load_profile(tmp_path / "p")
    assert "profile.toml" in str(e.value) and "budget.monthly_usd" in str(e.value)


def test_missing_profile_names_file(tmp_path):
    with pytest.raises(ProfileError, match="profile.toml"):
        load_profile(tmp_path)


def test_settings_parse_comma_separated_ids(monkeypatch):
    monkeypatch.setenv("ANALYST_CHAT_IDS", "-100123, 42")
    monkeypatch.setenv("ANALYST_ALLOWED_USER_IDS", "7")
    s = Settings(_env_file=None)
    assert s.chat_ids == [-100123, 42] and s.allowed_user_ids == [7]
    assert str(s.profile_dir) == "/profile" and s.eval_anthropic_api_key is None


def test_invalid_extra_pattern_fails_the_profile_load(tmp_path):
    shutil.copytree(DEMO, tmp_path / "p")
    f = tmp_path / "p" / "profile.toml"
    f.write_text(f.read_text().replace("extra_patterns = ['demo-internal-[a-z0-9]+']",
                                       "extra_patterns = ['ok', '(unclosed']"))
    with pytest.raises(ProfileError) as e:
        load_profile(tmp_path / "p")
    msg = str(e.value)
    assert "privacy.extra_patterns" in msg and "item 1" in msg and "(unclosed" in msg


def test_check_profile_rejects_invalid_extra_pattern(tmp_path, capsys):
    from analyst import cli
    shutil.copytree(DEMO, tmp_path / "p")
    f = tmp_path / "p" / "profile.toml"
    f.write_text(f.read_text().replace("extra_patterns = ['demo-internal-[a-z0-9]+']",
                                       "extra_patterns = ['(unclosed']"))
    assert cli.main(["check-profile", "--profile", str(tmp_path / "p"), "--no-db"]) == 1
    assert "privacy.extra_patterns" in capsys.readouterr().err


def test_repo_url_env_expansion(monkeypatch):
    from analyst.profile import env_refs, expand_env
    url = "https://x-access-token:${REPO_TOKEN}@github.com/acme/notes.git"
    assert env_refs(url) == ["REPO_TOKEN"]
    monkeypatch.setenv("REPO_TOKEN", "tok123")
    assert expand_env(url) == "https://x-access-token:tok123@github.com/acme/notes.git"
    monkeypatch.delenv("REPO_TOKEN")
    with pytest.raises(KeyError, match="REPO_TOKEN"):
        expand_env(url)
    assert expand_env("git@github.com:acme/notes.git") == "git@github.com:acme/notes.git"


def test_allowed_user_ids_star_allows_any_member(monkeypatch):
    from analyst.settings import Settings
    monkeypatch.setenv("ANALYST_ALLOWED_USER_IDS", "*")
    s = Settings(_env_file=None)
    assert s.allow_any_user and s.allowed_user_ids == []
    monkeypatch.setenv("ANALYST_ALLOWED_USER_IDS", "7,8")
    s = Settings(_env_file=None)
    assert not s.allow_any_user and s.allowed_user_ids == [7, 8]
