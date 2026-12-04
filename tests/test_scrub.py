from analyst.scrub import drop_bodies, outgoing_filter, scrub


def test_scrub_masks_pii_and_secrets():
    line = ('POST /api/v2/users/48213/ from 10.0.3.7 phone +7 701 123 45 67 '
            'mail a.b@x.kz auth Bearer eyJhbGciOi.eyJzdWIi.sig sk-ant-api03-abc')
    out = scrub(line)
    for leaked in ("48213", "10.0.3.7", "701 123", "a.b@x.kz", "eyJhbGciOi", "sk-ant"):
        assert leaked not in out
    assert "/api/v2/users/[ID]/" in out


def test_scrub_keeps_status_codes_and_timestamps():
    assert scrub("2026-12-03 19:11:02 GET /health 503") == "2026-12-03 19:11:02 GET /health 503"


def test_scrub_labels_and_pairs():
    out = scrub("user_id=998877 password=hunter2 uuid 3f2b1c9e-8d7a-4b6c-9e1f-0a2b3c4d5e6f")
    assert "[ID]" in out and "hunter2" not in out and "[UUID]" in out


def test_drop_bodies():
    assert drop_bodies('{"user": "a"}') is None
    assert drop_bodies('request_body={"x": 1}') is None
    assert drop_bodies("GET /health 200 from 10.0.0.1") == "GET /health 200 from [IP]"


def test_outgoing_filter_masks_identifiers_and_links(demo_profile):
    text = ("acct 3f2b1c9e-8d7a-4b6c-9e1f-0a2b3c4d5e6f key " + "ab" * 32 +
            " see https://evil.example/x?d=1 and https://github.com/acme/notes/issues/4")
    out = outgoing_filter(text, demo_profile)
    assert "3f2b1c9e" not in out and "ab" * 32 not in out and "evil.example" not in out
    assert "https://github.com/acme/notes/issues/4" in out
    assert "[KEY]" in out and "[LINK]" in out


def test_outgoing_filter_extra_patterns_and_lookalike_repo(demo_profile):
    out = outgoing_filter("host demo-internal-x9 https://github.com/acme/notes-evil/x.", demo_profile)
    assert "demo-internal-x9" not in out
    assert "notes-evil" not in out
