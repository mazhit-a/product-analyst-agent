import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from analyst import code
from analyst.code import code_history, code_read, code_search, configure, refresh_repos


def git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, check=True, capture_output=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd)},
    )


def make_profile(url="x"):
    return SimpleNamespace(repos=[SimpleNamespace(name="demo", url=url)])


@pytest.fixture
def repo(tmp_path):
    base = tmp_path / "repos"
    root = base / "demo"
    root.mkdir(parents=True)
    git(root, "init", "-q")
    (root / "app.py").write_text("def hello():\n    return '/api/route'\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first commit")
    (root / "app.py").write_text("def hello():\n    return '/api/route2'\n")
    git(root, "commit", "-qam", "second commit")
    (tmp_path / "secret.txt").write_text("secret")
    (root / "link").symlink_to(tmp_path / "secret.txt")
    configure(base, make_profile())
    return root


def test_code_search_finds_route(repo):
    out = code_search("demo", "/api/route")
    assert "app.py:2:" in out
    assert code_search("demo", "nomatchzzz") == "no matches"
    assert "app.py" in code_search("demo", "hello", glob="*.py")


def test_code_search_pattern_cannot_be_option(repo):
    assert code_search("demo", "--output=/tmp/x") == "no matches"
    with pytest.raises(PermissionError):
        code_search("demo", "x", glob=":(top)*")


def test_unknown_repo_rejected(repo):
    with pytest.raises(PermissionError):
        code_search("other", "x")
    with pytest.raises(PermissionError):
        code_read("../demo", "app.py")


def test_code_read_numbers_lines(repo):
    out = code_read("demo", "app.py", start=2)
    assert out.startswith("2:     return")


def test_code_read_rejects_path_escape(repo):
    with pytest.raises(PermissionError):
        code_read("demo", "../../etc/passwd")
    with pytest.raises(PermissionError):
        code_read("demo", "/etc/passwd")
    with pytest.raises(PermissionError):
        code_read("demo", "link")
    with pytest.raises(PermissionError):
        code_read("demo", ".git/config")


def test_code_read_caps_lines(repo):
    (repo / "big.txt").write_text("\n".join(str(i) for i in range(1000)))
    out = code_read("demo", "big.txt")
    assert len(out.splitlines()) == 401
    assert out.splitlines()[399].startswith("400:")


def test_code_history_rejects_other_subcommands(repo):
    for bad in (
        ["push"], ["checkout", "x"], [], ["-c", "core.pager=sh", "log"],
        ["log", "--output=/tmp/x"], ["log", "--out=/tmp/x"], ["log", "--ext-diff"],
        ["show", "--textconv"], ["log", "-c"], ["log", "-o", "x"], ["log", "-Ox"],
        ["log", "--exec=sh"], ["blame", "--contents", "x", "app.py"],
        ["log", "--git-dir=/tmp"], ["blame", "-S/etc/passwd", "app.py"],
        ["blame", "-S", "/etc/passwd", "app.py"], ["log", "--help"], ["log", "-h"],
    ):
        with pytest.raises(PermissionError):
            code_history("demo", bad)


def test_code_history_log_shows_commit_message(repo):
    out = code_history("demo", ["log", "--oneline"])
    assert "first commit" in out and "second commit" in out
    assert "return '/api/route2'" in code_history("demo", ["show", "HEAD"])
    assert "app.py" not in code_history("demo", ["log", "-n1", "--oneline"])


def test_code_history_caps_lines(repo):
    out = code_history("demo", ["log", "-p", "--stat"])
    assert len(out.splitlines()) <= 401


def test_refresh_repos_clone_then_fetch(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q")
    (src / "a.txt").write_text("one\n")
    git(src, "add", ".")
    git(src, "commit", "-q", "-m", "c1")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)], check=True)
    base = tmp_path / "repos"
    prof = make_profile(f"file://{bare}")
    configure(base, prof)
    first = refresh_repos(prof)
    assert set(first) == {"demo"} and not first["demo"].startswith("error")
    assert code_read("demo", "a.txt") == "1: one"
    (src / "a.txt").write_text("one\ntwo\n")
    git(src, "commit", "-qam", "c2")
    subprocess.run(["git", "push", "-q", str(bare), "HEAD"], cwd=src, check=True)
    second = refresh_repos(prof)
    assert second["demo"] != first["demo"]
    assert code_read("demo", "a.txt") == "1: one\n2: two"


def test_refresh_reports_error(tmp_path):
    prof = make_profile(f"file://{tmp_path}/missing.git")
    configure(tmp_path / "repos", prof)
    assert refresh_repos(prof)["demo"].startswith("error")


def test_pickaxe_allowed_for_log(repo):
    assert "second commit" in code_history("demo", ["log", "--oneline", "-Sroute2"])


def test_code_read_end_before_start_and_long_lines(repo):
    with pytest.raises(ValueError):
        code_read("demo", "app.py", start=5, end=2)
    (repo / "wide.txt").write_text("x" * 2000 + "\n")
    out = code_read("demo", "wide.txt")
    assert len(out) < 520 and out.endswith("…")


def test_refresh_expands_env_url_and_never_reports_the_token(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q")
    (src / "a.txt").write_text("one\n")
    git(src, "add", ".")
    git(src, "commit", "-q", "-m", "c1")
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(tmp_path / "remote.git")],
                   check=True)
    monkeypatch.setenv("REPO_DIR_SECRET", str(tmp_path))
    prof = make_profile("file://${REPO_DIR_SECRET}/remote.git")
    configure(tmp_path / "repos", prof)
    first = refresh_repos(prof)
    assert not first["demo"].startswith("error"), first
    assert refresh_repos(prof)["demo"] == first["demo"]  # fetch through the expanded URL

    monkeypatch.setenv("REPO_DIR_SECRET", str(tmp_path / "secret-path-xyz"))
    prof = make_profile("file://${REPO_DIR_SECRET}/missing.git")
    configure(tmp_path / "repos2", prof)
    err = refresh_repos(prof)["demo"]
    assert err.startswith("error") and "secret-path-xyz" not in err

    monkeypatch.delenv("REPO_DIR_SECRET")
    assert refresh_repos(prof)["demo"] == (
        "error: repos url: environment variable REPO_DIR_SECRET is not set")
