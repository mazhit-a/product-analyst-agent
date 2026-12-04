"""Read-only code tools over cloned repositories (search, read, history).

Security model: no shell, argument lists only, cwd pinned inside the repo, a 20 s
timeout, path confinement with ``resolve()`` + ``is_relative_to``, a git
subcommand allowlist and a denylist of options that execute or write.
"""

import os
import re
import subprocess
from pathlib import Path

from analyst.profile import env_refs, expand_env

TIMEOUT_S = 20
CLONE_TIMEOUT_S = 180
MAX_LINES = 400
FETCH_DEPTH = 500

_repos_dir: Path | None = None
_repo_names: list[str] = []

_HISTORY_SUBCOMMANDS = {"log", "show", "blame"}
# Long options that execute programs, write files, read arbitrary files or
# redirect git. Git accepts unique abbreviations, so prefixes are rejected too.
_DENIED_LONG = (
    "--exec",
    "--exec-path",
    "--output",
    "--ext-diff",
    "--textconv",
    "--config-env",
    "--git-dir",
    "--work-tree",
    "--contents",
    "--ignore-revs-file",
    "--open-files-in-pager",
    "--upload-pack",
    "--receive-pack",
    "--orderfile",
    "--no-index",
    "--help",
)
MAX_LINE_CHARS = 500
# Short options permitted for history commands; everything else (notably -c, -o,
# -O) is rejected.
_ALLOWED_SHORT = re.compile(
    r"^-(?:\d+|n\d*|L[^\s]+|S.+|G.+|C\d*|M\d*|[pwsbelfFtqvaz])$"
)


def configure(repos_dir: Path, profile) -> None:
    global _repos_dir, _repo_names
    _repos_dir = Path(repos_dir).resolve()
    _repo_names = [r.name for r in profile.repos]


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_PAGER="cat",
        PAGER="cat",
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_SYSTEM="/dev/null",
        GIT_OPTIONAL_LOCKS="0",
    )
    return env


def _git(args: list[str], cwd: Path, timeout: int = TIMEOUT_S) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "--no-pager", *args],
        cwd=cwd,
        env=_git_env(),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
        shell=False,
        stdin=subprocess.DEVNULL,
    )


def _repo_root(repo: str) -> Path:
    if _repos_dir is None:
        raise RuntimeError("code tools are not configured")
    if repo not in _repo_names:
        raise PermissionError(f"unknown repo: {repo!r}")
    root = (_repos_dir / repo).resolve()
    if not root.is_relative_to(_repos_dir) or not root.is_dir():
        raise PermissionError(f"repo not available: {repo!r}")
    return root


def _clip(text: str, limit: int = MAX_LINES) -> str:
    lines = text.splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    return "\n".join(lines[:limit]) + f"\n[truncated: showing {limit} of {len(lines)} lines]"


def _run_checked(args: list[str], root: Path) -> str:
    try:
        proc = _git(args, root)
    except subprocess.TimeoutExpired:
        return f"error: git timed out after {TIMEOUT_S}s"
    if proc.returncode not in (0, 1):
        return f"error: {proc.stderr.strip()[:500]}"
    return proc.stdout


def code_search(repo: str, pattern: str, glob: str | None = None, limit: int = 50) -> str:
    root = _repo_root(repo)
    limit = max(1, min(int(limit), MAX_LINES))
    args = ["grep", "-n", "-I", "-E", "-e", pattern]
    if glob:
        if glob.startswith(":") or glob.startswith("-") or ".." in Path(glob).parts:
            raise PermissionError(f"invalid glob: {glob!r}")
        args += ["--", glob]
    out = _run_checked(args, root)
    if out.startswith("error:"):
        return out
    lines = out.splitlines()
    if not lines:
        return "no matches"
    res = "\n".join(lines[:limit])
    if len(lines) > limit:
        res += f"\n[truncated: showing {limit} of {len(lines)} matches]"
    return res


def code_read(repo: str, path: str, start: int = 1, end: int | None = None) -> str:
    root = _repo_root(repo)
    target = (root / path).resolve()
    if not target.is_relative_to(root) or ".git" in target.relative_to(root).parts:
        raise PermissionError(f"path escapes repo: {path!r}")
    if not target.is_file():
        raise FileNotFoundError(f"not a file: {path}")
    start = max(1, int(start))
    if end is not None and int(end) < start:
        raise ValueError(f"end ({end}) is before start ({start})")
    stop = start + MAX_LINES - 1 if end is None else min(int(end), start + MAX_LINES - 1)
    out = []
    with target.open("r", encoding="utf-8", errors="replace") as fh:
        for no, line in enumerate(fh, 1):
            if no < start:
                continue
            if no > stop:
                out.append(f"[truncated at line {stop}]")
                break
            text = line.rstrip("\n").rstrip("\r")
            if len(text) > MAX_LINE_CHARS:
                text = text[:MAX_LINE_CHARS] + "…"
            out.append(f"{no}: {text}")
    return "\n".join(out)


def _check_history_args(args: list[str]) -> None:
    if not args or args[0] not in _HISTORY_SUBCOMMANDS:
        raise PermissionError("only git log, show and blame are allowed")
    for arg in args[1:]:
        if arg == "--":
            break
        if args[0] == "blame" and arg.startswith("-S"):
            # blame -S reads a revisions file from an arbitrary path
            raise PermissionError(f"option not allowed for blame: {arg}")
        if arg == "-" or not arg.startswith("-"):
            continue
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if any(d.startswith(name) for d in _DENIED_LONG):
                raise PermissionError(f"option not allowed: {arg}")
        elif not _ALLOWED_SHORT.match(arg):
            raise PermissionError(f"option not allowed: {arg}")


def code_history(repo: str, args: list[str]) -> str:
    root = _repo_root(repo)
    args = [str(a) for a in args]
    _check_history_args(args)
    sub, rest = args[0], args[1:]
    extra = ["--no-ext-diff", "--no-textconv"] if sub in ("log", "show") else []
    out = _run_checked([sub, *extra, *rest], root)
    return _clip(out)


def refresh_repos(profile) -> dict[str, str]:
    if _repos_dir is None:
        raise RuntimeError("code tools are not configured")
    _repos_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, str] = {}
    for repo in profile.repos:
        dest = (_repos_dir / repo.name).resolve()
        if not dest.is_relative_to(_repos_dir) or dest == _repos_dir:
            result[repo.name] = "error: invalid repo name"
            continue
        try:
            url = expand_env(repo.url)
        except KeyError as exc:
            result[repo.name] = f"error: repos url: {exc.args[0]}"
            continue
        try:
            if not (dest / ".git").exists():
                proc = _git(
                    ["clone", f"--depth={FETCH_DEPTH}", "--", url, str(dest)],
                    _repos_dir,
                    CLONE_TIMEOUT_S,
                )
            else:
                proc = None
                if url != repo.url:
                    # Pick up a rotated token kept in the environment.
                    proc = _git(["remote", "set-url", "origin", url], dest)
                if proc is None or proc.returncode == 0:
                    proc = _git(["fetch", f"--depth={FETCH_DEPTH}", "origin"], dest,
                                CLONE_TIMEOUT_S)
                if proc.returncode == 0:
                    proc = _git(["reset", "--hard", "origin/HEAD"], dest, CLONE_TIMEOUT_S)
            if proc.returncode != 0:
                # git may quote the remote URL: never let an expanded token reach a log.
                err = proc.stderr.strip()
                if url != repo.url:
                    err = err.replace(url, repo.url)
                    for name in env_refs(repo.url):
                        value = os.environ.get(name, "")
                        if len(value) >= 4:
                            err = err.replace(value, "[REDACTED]")
                result[repo.name] = f"error: {err[:300]}"
                continue
            sha = _git(["rev-parse", "--short", "HEAD"], dest)
            result[repo.name] = sha.stdout.strip()
        except subprocess.TimeoutExpired:
            result[repo.name] = "error: timed out"
    _repo_names[:] = [r.name for r in profile.repos]
    return result
