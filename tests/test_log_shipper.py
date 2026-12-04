import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host"))
import log_shipper  # noqa: E402

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def fake_docker():
    calls = []
    outputs = {}

    def docker(name, since):
        calls.append((name, since))
        return outputs.get(name, "")

    docker.calls = calls
    docker.outputs = outputs
    return docker


def test_shipper_writes_scrubbed_lines_and_advances_cursor(tmp_path, fake_docker):
    fake_docker.outputs["api"] = (
        "2026-03-10T10:00:00.000000001Z user a@b.com failed\n"
        "2026-03-10T10:00:01.000000000Z request body: {\"x\": 1}\n"
        "2026-03-10T10:00:02.000000000Z GET /v1/users/123456 503\n"
    )
    log_shipper.ship(["api"], tmp_path, docker=fake_docker, now=NOW)
    text = (tmp_path / "api" / "2026-03-10.log").read_text()
    assert "a@b.com" not in text and "[EMAIL]" in text
    assert "body" not in text and "123456" not in text
    cursors = json.loads((tmp_path / ".cursors.json").read_text())
    assert cursors["api"] == "2026-03-10T10:00:02.000000000Z"
    # second run: cursor passed, already-seen line (inclusive since) not duplicated
    fake_docker.outputs["api"] = (
        "2026-03-10T10:00:02.000000000Z GET /v1/users/123456 503\n"
        "2026-03-10T10:00:03.000000000Z next\n"
    )
    log_shipper.ship(["api"], tmp_path, docker=fake_docker, now=NOW)
    assert fake_docker.calls[-1] == ("api", "2026-03-10T10:00:02.000000000Z")
    lines = (tmp_path / "api" / "2026-03-10.log").read_text().splitlines()
    assert len(lines) == 3 and lines[-1].endswith("next")


def test_shipper_failure_of_one_container_does_not_stop_others(tmp_path, fake_docker):
    def docker(name, since):
        if name == "bad":
            raise RuntimeError("boom")
        return "2026-03-10T10:00:00Z ok\n"

    log_shipper.ship(["bad", "good"], tmp_path, docker=docker, now=NOW)
    assert (tmp_path / "good" / "2026-03-10.log").exists()


def test_shipper_deletes_files_past_retention(tmp_path, fake_docker):
    d = tmp_path / "api"
    d.mkdir()
    (d / "2026-01-01.log").write_text("old\n")
    (d / "2026-03-09.log").write_text("new\n")
    log_shipper.ship(["api"], tmp_path, retention_days=30, docker=fake_docker, now=NOW)
    assert not (d / "2026-01-01.log").exists()
    assert (d / "2026-03-09.log").exists()


def test_shipper_scrub_matches_package():
    assert (ROOT / "host/scrub_vendored.py").read_bytes() == (ROOT / "analyst/scrub.py").read_bytes()


def test_shipper_is_stdlib_only():
    import ast

    tree = ast.parse((ROOT / "host/log_shipper.py").read_text())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add(node.module.split(".")[0])
    assert mods - set(sys.stdlib_module_names) == {"scrub_vendored"}


def test_shipper_drops_timestamped_json_and_multiline_bodies(tmp_path, fake_docker):
    fake_docker.outputs["api"] = (
        '2026-03-10T10:00:00Z {"name":"Ann","note":"hi"}\n'
        "2026-03-10T10:00:01Z request received {\n"
        '2026-03-10T10:00:02Z   "name": "Ann",\n'
        '2026-03-10T10:00:03Z   "tags": [\n'
        "2026-03-10T10:00:04Z   ]\n"
        "2026-03-10T10:00:05Z }\n"
        "2026-03-10T10:00:06Z payload: {\n"
        '2026-03-10T10:00:07Z "secret": "x"\n'
        "2026-03-10T10:00:08Z kept line\n"
    )
    log_shipper.ship(["api"], tmp_path, docker=fake_docker, now=NOW)
    text = (tmp_path / "api" / "2026-03-10.log").read_text()
    assert "Ann" not in text and "secret" not in text and "payload" not in text
    assert text.splitlines() == ["2026-03-10T10:00:08Z kept line"]


def test_shipper_persists_first_cursor_when_second_container_oserror(tmp_path):
    def docker(name, since):
        return "2026-03-10T10:00:00Z ok\n"

    real_open = open

    def flaky(path, *a, **k):
        if "second" in str(path):
            raise OSError("disk full")
        return real_open(path, *a, **k)

    import builtins

    orig = builtins.open
    builtins.open = flaky
    try:
        log_shipper.ship(["first", "second"], tmp_path, docker=docker, now=NOW)
    finally:
        builtins.open = orig
    cursors = json.loads((tmp_path / ".cursors.json").read_text())
    assert cursors == {"first": "2026-03-10T10:00:00Z"}


def test_shipper_rejects_bad_names_and_ignores_non_day_files(tmp_path, fake_docker):
    d = tmp_path / "api"
    d.mkdir()
    (d / "notes.log").write_text("keep\n")
    assert log_shipper.ship(["../x", "a/b"], tmp_path, docker=fake_docker, now=NOW) == {}
    log_shipper.ship(["api"], tmp_path, docker=fake_docker, now=NOW)
    assert (d / "notes.log").exists()
