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
    out = scrub("user_id=998877 password=hunter2xyz9 uuid 3f2b1c9e-8d7a-4b6c-9e1f-0a2b3c4d5e6f")
    assert "[ID]" in out and "hunter2xyz9" not in out and "[UUID]" in out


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


def test_links_with_query_or_other_paths_are_masked(demo_profile):
    for url in ("https://github.com/acme/notes/issues/new?body=secret%20data",
                "https://github.com/acme/notes/issues/4?x=a@b.co",
                "https://github.com/acme/notes/blob/main/x.py",
                "https://github.com/acme/notes/issues/4#frag"):
        out = outgoing_filter(f"see {url} ok", demo_profile)
        assert out == "see [LINK] ok", out


def test_issue_and_pr_links_kept(demo_profile):
    for url in ("https://github.com/acme/notes", "https://github.com/acme/notes/issues/12345",
                "https://github.com/acme/notes/pull/7#issuecomment-99"):
        assert outgoing_filter(f"see {url}.", demo_profile) == f"see {url}."


def test_prose_not_masked():
    for s in ("basic plan", "Basic plan upgrade", "token: expired", "password: required",
              "Bearer token missing"):
        assert scrub(s) == s


def test_secret_pair_with_secret_value_masked():
    assert scrub("api_key=abcd1234efgh") == "api_key=[SECRET]"
    assert "AbCdEf" not in scrub("Authorization: Bearer AbCdEfGhIjKlMnOpQr")


def test_phone_does_not_swallow_following_date():
    out = scrub("+7 701 123 45 67 2026-12-03 19:11 err")
    assert out == "[PHONE] 2026-12-03 19:11 err", out


def test_phone_with_parentheses_and_dashes():
    assert scrub("+7 (701) 123-45-67 x") == "[PHONE] x"
    assert scrub("+7 (701) 123-45-67 2026-12-03 19:11 err") == "[PHONE] 2026-12-03 19:11 err"


def test_scrub_masks_telegram_bot_token():
    token = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw1"
    out = scrub(f"The token `{token}` was rejected; https://api.telegram.org/bot{token}/getMe")
    assert token not in out and "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw1" not in out
    assert scrub("at 12:30:45 on port 5432") == "at 12:30:45 on port 5432"


def test_bot_token_masked_with_bot_prefix_and_word_prefix():
    secret = "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw1"
    for text in (f"bot123456789:{secret}", f"x_bot123456789:{secret}", f"token=abc123456789:{secret}"):
        assert secret not in scrub(text), text
    assert scrub("at 12:30:45 on port 5432") == "at 12:30:45 on port 5432"
