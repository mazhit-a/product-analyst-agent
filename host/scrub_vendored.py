"""Deterministic scrubbing of logs and outgoing text.

Standard library only: this file is vendored byte-identical into a stdlib-only
host script, so it must not import pydantic or anything from ``analyst``.
"""

import functools
import re

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_BEARER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{16,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
_PROVIDER_TOKEN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"
)
# Telegram bot token: "<bot id>:<35-character secret>".
_BOT_TOKEN = re.compile(r"(?<![0-9])\d{5,12}:[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_-])")
_SK = re.compile(r"\bsk-[A-Za-z0-9_-]+")
_SECRET_PAIR = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|apikey|authorization)(\s*[=:]\s*)(?!\[)([^\s,;&\"']{8,})"
)
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-fA-F]{1,4}:){4,7}[0-9a-fA-F]{1,4}(?![\w:])")
_PHONE = re.compile(
    r"(?<![\w+])\+\d(?:[\s().-]{0,2}(?!\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2})\d){6,14}(?!\d)"
)
_PHONE_LOCAL = re.compile(
    r"(?<![\w.-])8[\s-]?\(?\d{3}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?![\w-])"
)
_PATH_ID = re.compile(r"(?<=/)\d{4,}(?=/|$|[?#\s\"'),;])")
_ID_PAIR = re.compile(r"(?i)\b([A-Za-z_]*id)=\d{4,}")
_HEX_KEY = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")
# URL-like tokens masked in outgoing text, case-insensitively: any scheme
# ("ftp://", "HTTPS://"), protocol-relative "//host.tld", "www." and a bare
# "domain.tld" directly followed by a path ("/") or a query ("?x"). A bare domain
# without a path or query ("example.com") is NOT masked: it cannot be told apart
# from file names such as "db.py". The bare form needs letters-only TLDs and no
# "/", ".", "@" or word character before it, so "analyst/db.py", "v1.2" and "e.g."
# stay; a phrase like "Node.js/TypeScript" is masked as a link (accepted trade-off).
_URL_CHARS = r"[^\s<>\"')\]]"
_URL = re.compile(
    r"(?i)(?:"
    r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://"
    r"|(?<![\w/:.])//(?=[a-z0-9-]+(?:\.[a-z0-9-]+)+)"
    r"|(?<![\w@./-])www\."
    r"|(?<![\w@./-])(?=(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/|\?" + _URL_CHARS + r"))"
    r")" + _URL_CHARS + r"+"
)
_BODY = re.compile(
    r"(?i)(?:\b(?:request|response|req|resp|http)[_ -]?body\b|[\"']?\bbody[\"']?\s*[=:]|\bpayload\b\s*[=:]|\bpost data\b)"
)


def _looks_secret(value: str) -> bool:
    return (
        any(c.isdigit() for c in value)
        or bool(re.fullmatch(r"[0-9a-fA-F]+", value))
        or any(c in value for c in "+/=")
    )


def _mask_secret_pair(m: "re.Match[str]") -> str:
    if _looks_secret(m.group(3)):
        return f"{m.group(1)}{m.group(2)}[SECRET]"
    return m.group(0)


def scrub(text: str) -> str:
    """Mask emails, phones, tokens, secrets, IPs, UUIDs and numeric identifiers."""
    text = _EMAIL.sub("[EMAIL]", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} [TOKEN]", text)
    text = _JWT.sub("[TOKEN]", text)
    text = _PROVIDER_TOKEN.sub("[TOKEN]", text)
    text = _BOT_TOKEN.sub("[TOKEN]", text)
    text = _SK.sub("[SECRET]", text)
    text = _SECRET_PAIR.sub(_mask_secret_pair, text)
    text = _UUID.sub("[UUID]", text)
    text = _IPV4.sub("[IP]", text)
    text = _IPV6.sub("[IP]", text)
    text = _PHONE.sub("[PHONE]", text)
    text = _PHONE_LOCAL.sub("[PHONE]", text)
    text = _PATH_ID.sub("[ID]", text)
    text = _ID_PAIR.sub(lambda m: f"{m.group(1)}=[ID]", text)
    return text


def drop_bodies(line: str) -> str | None:
    """Return the scrubbed line, or None when it carries a request/response body."""
    stripped = line.strip()
    if not stripped:
        return line
    if stripped[0] in "{[" and stripped[-1] in "}]":
        return None
    if _BODY.search(line):
        return None
    return scrub(line)


def _allowed_link(url: str, repos: list[str]) -> bool:
    for repo in repos:
        pattern = (
            r"https://github\.com/" + re.escape(repo)
            + r"(?:/(?:issues|pull)/\d+(?:#issuecomment-\d+)?)?"
        )
        if re.fullmatch(pattern, url):
            return True
    return False


def _filter_segment(text: str, patterns: list[re.Pattern]) -> str:
    text = scrub(text)
    text = _HEX_KEY.sub("[KEY]", text)
    for pattern in patterns:
        text = pattern.sub("[REDACTED]", text)
    return text


@functools.lru_cache(maxsize=64)
def _compiled(patterns: tuple[str, ...]) -> tuple[re.Pattern, ...]:
    """Compile the profile's extra patterns once (validated when the profile loads)."""
    return tuple(re.compile(p) for p in patterns)


def outgoing_filter(text: str, profile) -> str:
    """Final filter for every outgoing message or issue.

    ``profile`` is duck-typed: only ``profile.privacy.extra_patterns`` and
    ``profile.github.repos`` are read.
    """
    patterns = _compiled(tuple(profile.privacy.extra_patterns))
    repos = list(profile.github.repos)
    out: list[str] = []
    pos = 0
    for match in _URL.finditer(text):
        url = match.group(0)
        trail = ""
        while url and url[-1] in ".,;:!?":
            trail = url[-1] + trail
            url = url[:-1]
        out.append(_filter_segment(text[pos : match.start()], patterns))
        out.append(url if _allowed_link(url, repos) else "[LINK]")
        out.append(_filter_segment(trail, patterns))
        pos = match.end()
    out.append(_filter_segment(text[pos:], patterns))
    return "".join(out)
