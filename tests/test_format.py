from analyst.format import StatusData, format_status, split_message


def test_split_message_respects_limit():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    chunks = split_message(text, limit=500)
    assert len(chunks) > 1
    assert all(0 < len(c) <= 500 for c in chunks)
    assert "".join(c.replace("\n", "") for c in chunks).replace(" ", "") == text.replace(
        "\n", ""
    ).replace(" ", "")


def test_split_message_hard_cut_without_separators():
    chunks = split_message("a" * 25, limit=10)
    assert [len(c) for c in chunks] == [10, 10, 5]


def test_split_message_short_and_empty():
    assert split_message("hello") == ["hello"]
    assert split_message("") == []


def test_format_status_lists_everything():
    text = format_status(
        StatusData(2.5, 10, None, "#3 review", ["#3 review x"], 2, 4, 3, 1)
    )
    assert "$2.50 of $10.00" in text and "none yet" in text
    assert "Errors in the last 24 h: 2" in text and "Alerts this month: 4" in text


# --- Markdown to Telegram HTML ---------------------------------------------------

from analyst.format import strip_markdown, to_telegram_html  # noqa: E402


def test_bold_italic_code_and_escaping():
    out = to_telegram_html("**Alert** with *all* `a<b>` & <tag>")
    assert out == "<b>Alert</b> with <i>all</i> <code>a&lt;b&gt;</code> &amp; &lt;tag&gt;"


def test_snake_case_and_lone_asterisks_stay_literal():
    assert to_telegram_html("payments_stuck and 2 * 3 * 4") == "payments_stuck and 2 * 3 * 4"


def test_headings_bullets_and_rules():
    out = to_telegram_html("## Evidence\n- one\n  - two\n---\ntext")
    assert out == "<b>Evidence</b>\n• one\n    ◦ two\n\ntext"


def test_table_becomes_bullets_and_skips_empty_cells():
    md = "| Status | Orders | Amount |\n|---|---|---|\n| Fulfilled | 3 | 50 |\n| Cancelled | 43 | — |"
    assert to_telegram_html(md) == (
        "• <b>Fulfilled</b> — Orders: 3 · Amount: 50\n• <b>Cancelled</b> — Orders: 43"
    )


def test_code_fence_is_pre_and_escaped():
    assert to_telegram_html("```\nSELECT 1 < 2\n```") == "<pre>SELECT 1 &lt; 2</pre>"


def test_link_keeps_label_only():
    assert to_telegram_html("see [the issue](x)") == "see the issue"


def test_strip_markdown_is_plain_text():
    assert strip_markdown("**A** & `b` | x") == "A & b | x"
