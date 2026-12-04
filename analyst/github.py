"""GitHub issue client limited to allowlisted repositories."""

from typing import Protocol, runtime_checkable

import httpx

from analyst.scrub import outgoing_filter

API = "https://api.github.com"
SIGNATURE = "_Filed by the product analyst agent._"


class GitHubError(Exception):
    """Raised on a non-2xx GitHub response; never contains the token."""


@runtime_checkable
class IssueTracker(Protocol):
    def create_issue(self, repo: str, title: str, body: str) -> str: ...

    def comment_issue(self, repo: str, number: int, body: str) -> str: ...


class GitHubTracker:
    def __init__(self, token: str, profile, transport: httpx.BaseTransport | None = None):
        self._profile = profile
        self._client = httpx.Client(
            base_url=API,
            transport=transport,
            timeout=30.0,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def _check_repo(self, repo: str) -> None:
        if repo not in self._profile.github.repos:
            raise PermissionError(f"repository {repo!r} is not allowlisted")

    def _body(self, body: str) -> str:
        return f"{outgoing_filter(body, self._profile)}\n\n{SIGNATURE}"

    def _post(self, path: str, payload: dict) -> str:
        resp = self._client.post(path, json=payload)
        if not 200 <= resp.status_code < 300:
            try:
                message = resp.json().get("message", "")
            except Exception:
                message = resp.text[:200]
            raise GitHubError(f"GitHub API returned {resp.status_code}: {message}")
        return resp.json()["html_url"]

    def create_issue(self, repo: str, title: str, body: str) -> str:
        self._check_repo(repo)
        return self._post(
            f"/repos/{repo}/issues",
            {"title": outgoing_filter(title, self._profile), "body": self._body(body)},
        )

    def comment_issue(self, repo: str, number: int, body: str) -> str:
        self._check_repo(repo)
        return self._post(
            f"/repos/{repo}/issues/{int(number)}/comments", {"body": self._body(body)}
        )


_tracker: IssueTracker | None = None


def configure(token: str, profile, transport: httpx.BaseTransport | None = None) -> None:
    global _tracker
    _tracker = GitHubTracker(token, profile, transport)


def _get() -> IssueTracker:
    if _tracker is None:
        raise RuntimeError("github.configure() has not been called")
    return _tracker


def create_issue(repo: str, title: str, body: str) -> str:
    return _get().create_issue(repo, title, body)


def comment_issue(repo: str, number: int, body: str) -> str:
    return _get().comment_issue(repo, number, body)
