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
