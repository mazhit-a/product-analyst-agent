"""Named, parameterised metric queries defined by the profile."""

import re
from decimal import Decimal
from dataclasses import dataclass, field
from typing import Any

from analyst import db
from analyst.profile import Profile

_state: dict[str, Any] = {}


@dataclass
class NamedQuery:
    name: str
    description: str
    sql: str
    params: dict[str, str] = field(default_factory=dict)  # name -> "type[=default]"
    sensitive: list[str] = field(default_factory=list)


_CASTS = {"int": int, "float": float, "str": str}


def _parse_header(text: str) -> dict[str, str]:
    header: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"--\s*(description|params|sensitive)\s*:\s*(.*)$", line.strip())
        if m:
            header[m.group(1)] = m.group(2).strip()
    return header


def _parse_params(spec: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in filter(None, (p.strip() for p in spec.split(","))):
        name, _, rest = item.partition(":")
        out[name.strip()] = rest.strip()
    return out


def _convert(name: str, spec: str, value: Any) -> Any:
    kind = spec.partition("=")[0].strip() or "str"
    if kind not in _CASTS:
        raise ValueError(f"unsupported parameter type {kind!r} for {name}")
    try:
        return _CASTS[kind](value)
    except (TypeError, ValueError):
        raise ValueError(f"parameter {name} must be {kind}") from None


def _default(name: str, spec: str) -> Any:
    if "=" not in spec:
        raise ValueError(f"missing required parameter {name}")
    return _convert(name, spec, spec.partition("=")[2].strip())


def load_metrics(profile: Profile) -> dict[str, NamedQuery]:
    queries: dict[str, NamedQuery] = {}
    if profile.root is None:
        return queries
    for path in sorted((profile.root / "queries").glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        header = _parse_header(text)
        # internal_filter is trusted operator SQL from the profile, not user input.
        sql = text.replace("{internal_filter}", f"({profile.db.internal_filter})")
        queries[path.stem] = NamedQuery(
            name=path.stem,
            description=header.get("description", ""),
            sql=sql,
            params=_parse_params(header.get("params", "")),
            sensitive=[s.strip() for s in header.get("sensitive", "").split(",") if s.strip()],
        )
    return queries


def configure(profile: Profile) -> None:
    _state["profile"] = profile
    _state["queries"] = load_metrics(profile)


def default_params(query: NamedQuery, profile: Profile | None = None) -> dict[str, Any]:
    profile = profile or _state["profile"]
    params = {n: _default(n, s) for n, s in query.params.items()}
    params["extra_internal"] = list(profile.db.extra_internal_ids)
    return params


def run_metric(name: str, **params: Any) -> db.QueryResult:
    if "profile" not in _state:
        raise RuntimeError("analyst.metrics.configure() has not been called")
    profile: Profile = _state["profile"]
    queries: dict[str, NamedQuery] = _state["queries"]
    if name not in queries:
        raise ValueError(f"unknown metric {name!r}; available: {', '.join(sorted(queries))}")
    query = queries[name]
    unknown = set(params) - set(query.params)
    if unknown:
        raise ValueError(f"unknown parameters for {name}: {', '.join(sorted(unknown))}")
    bound = {
        n: _convert(n, s, params[n]) if n in params else _default(n, s)
        for n, s in query.params.items()
    }
    bound["extra_internal"] = list(profile.db.extra_internal_ids)
    result = db.run_select(query.sql, bound)
    return _suppress(result, query, profile)


def _suppress(result: db.QueryResult, query: NamedQuery, profile: Profile) -> db.QueryResult:
    if not query.sensitive:
        return result
    minimums = profile.privacy.sensitive_groups
    idx = {}
    for col in query.sensitive:
        if col not in result.columns:
            raise ValueError(f"sensitive column {col!r} not in result of {query.name}")
        if col not in minimums:
            raise ValueError(f"no minimum for sensitive group {col!r} in profile")
        idx[result.columns.index(col)] = minimums[col]
    rows = []
    for row in result.rows:
        row = list(row)
        hit = False
        for i, minimum in idx.items():
            if isinstance(row[i], (int, float, Decimal)) and row[i] < minimum:
                row[i] = None
                hit = True
        rows.append(tuple(row + [hit]))
    return db.QueryResult(result.columns + ["suppressed"], rows, result.truncated)
