import json

import httpx
import pytest

from analyst import github

TOKEN = "ghp_supersecrettoken1234567890"


@pytest.fixture
def mock_gh(demo_profile):
    calls = []
    state = {"status": 201, "json": {"html_url": "https://github.com/acme/notes/issues/7"}}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(state["status"], json=state["json"])

    github.configure(TOKEN, demo_profile, transport=httpx.MockTransport(handler))
    yield calls, state
    github._tracker = None


def test_create_issue_posts_filtered_body(mock_gh):
    calls, _ = mock_gh
    url = github.create_issue("acme/notes", "Bug for a@b.com", "Contact a@b.com please")
    assert url == "https://github.com/acme/notes/issues/7"
    req = calls[0]
    assert req.method == "POST"
    assert str(req.url) == "https://api.github.com/repos/acme/notes/issues"
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"
    assert req.headers["X-GitHub-Api-Version"] == "2022-11-28"
    payload = json.loads(req.content)
    assert "[EMAIL]" in payload["body"] and "a@b.com" not in payload["body"]
    assert "a@b.com" not in payload["title"]
    assert payload["body"].endswith("_Filed by the product analyst agent._")
    assert "labels" not in payload and "assignees" not in payload


def test_comment_issue(mock_gh):
    calls, state = mock_gh
    state["json"] = {"html_url": "https://github.com/acme/notes/issues/7#issuecomment-1"}
    url = github.comment_issue("acme/notes", 7, "hello a@b.com")
    assert url.endswith("#issuecomment-1")
    assert str(calls[0].url) == "https://api.github.com/repos/acme/notes/issues/7/comments"
    body = json.loads(calls[0].content)["body"]
    assert "[EMAIL]" in body and body.endswith("_Filed by the product analyst agent._")


def test_rejects_unlisted_repo(mock_gh):
    calls, _ = mock_gh
    with pytest.raises(PermissionError):
        github.create_issue("evil/repo", "t", "b")
    with pytest.raises(PermissionError):
        github.comment_issue("evil/repo", 1, "b")
    assert calls == []


def test_error_names_status_and_message_without_token(mock_gh):
    _, state = mock_gh
    state["status"], state["json"] = 403, {"message": "Resource not accessible"}
    with pytest.raises(github.GitHubError) as e:
        github.create_issue("acme/notes", "t", "b")
    assert "403" in str(e.value) and "Resource not accessible" in str(e.value)
    assert TOKEN not in str(e.value)


def test_tracker_satisfies_protocol(demo_profile):
    t = github.GitHubTracker(TOKEN, demo_profile)
    assert isinstance(t, github.IssueTracker)


def test_unconfigured_raises():
    github._tracker = None
    with pytest.raises(RuntimeError):
        github.create_issue("acme/notes", "t", "b")
