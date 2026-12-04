"""Documentation stays in step with the code it describes."""

import re
import typing
from pathlib import Path

from pydantic import BaseModel

from analyst.profile import Profile
from analyst.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
RUNTIME_ONLY = {"prompt_files", "metrics_md", "root"}  # loaded from files, not set in TOML


def _model_of(annotation):
    """The BaseModel inside ``X``, ``list[X]`` or ``X | None``, plus a list marker."""
    origin = typing.get_origin(annotation)
    if origin in (list, typing.Union) or str(origin) == "<class 'types.UnionType'>":
        for arg in typing.get_args(annotation):
            found, is_list = _model_of(arg)
            if found:
                return found, is_list or origin is list
        return None, False
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False
    return None, False


def profile_keys(model=Profile, prefix="") -> list[str]:
    keys = []
    for name, field in model.model_fields.items():
        if not prefix and name in RUNTIME_ONLY:
            continue
        sub, is_list = _model_of(field.annotation)
        path = f"{prefix}{name}"
        if sub is None:
            keys.append(path)
        else:
            keys += profile_keys(sub, f"{path}[]." if is_list else f"{path}.")
    return keys


def test_profile_key_walk_covers_nested_models():
    keys = profile_keys()
    assert {"name", "db.schema", "schedule.review_weekday", "repos[].url",
            "privacy.sensitive_groups"} <= set(keys)
    assert not RUNTIME_ONLY & set(keys)


def test_profile_reference_lists_all_keys():
    text = (DOCS / "profile-reference.md").read_text(encoding="utf-8")
    missing = [k for k in profile_keys() if f"`{k}`" not in text]
    assert not missing, f"docs/profile-reference.md does not document: {missing}"


def test_operations_lists_every_environment_variable():
    text = (DOCS / "operations.md").read_text(encoding="utf-8")
    names = [f"ANALYST_{n.upper()}" for n in Settings.model_fields]
    missing = [n for n in names if f"`{n}`" not in text]
    assert not missing, f"docs/operations.md does not document: {missing}"


def test_docs_do_not_reference_the_removed_template_path():
    for path in [*DOCS.rglob("*.md"), ROOT / "README.md"]:
        assert "profile.template/" not in path.read_text(encoding="utf-8"), path


def test_relative_links_resolve():
    link = re.compile(r"\]\((?!https?:|#|mailto:)([^)#\s]+)")
    for path in [*DOCS.rglob("*.md"), ROOT / "README.md", ROOT / "host" / "README.md"]:
        for target in link.findall(path.read_text(encoding="utf-8")):
            assert (path.parent / target).exists(), f"{path.relative_to(ROOT)}: {target}"


def test_dockerfile_is_non_root_with_git_and_healthcheck():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM python:3.12-slim$", text, re.M)
    assert re.search(r"^USER\s+(?!root)\S+", text, re.M)
    assert "git" in text and "HEALTHCHECK" in text and "/data/heartbeat" in text
    assert "docker.io" not in text and "docker-ce" not in text


def test_docs_explain_data_directory_ownership():
    for name in ("operations.md", "getting-started.md"):
        assert "10001" in (DOCS / name).read_text(encoding="utf-8"), name
