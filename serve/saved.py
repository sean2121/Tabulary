"""Saved queries: a SPARQL query a steward has checked, kept under a name so that an LLM client runs it as it is
instead of writing its own. `$name` in the text is a parameter; the client gives its value, which is inserted as a
string literal, so the shape of the query never changes.
"""
from __future__ import annotations

import re

from server import drafts as D

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,59}$")
PARAM_RE = re.compile(r"\$([a-z_][a-z0-9_]*)")

with D.db() as _c:
    _c.execute("""CREATE TABLE IF NOT EXISTS draft_queries (
        id TEXT PRIMARY KEY, draft_id TEXT, name TEXT, description TEXT, sparql TEXT, created_at TEXT,
        checked_stamp TEXT, error TEXT)""")


def params(sparql: str) -> list[str]:
    return list(dict.fromkeys(PARAM_RE.findall(sparql)))


def fill(sparql: str, values: dict) -> str:
    """The query with every $name replaced by its value as a string literal. Raises ValueError for a missing one."""
    missing = [p for p in params(sparql) if values.get(p) in (None, "")]
    if missing:
        raise ValueError("missing value for " + ", ".join("$" + p for p in missing))

    def lit(m: re.Match) -> str:
        v = str(values[m.group(1)])
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ") + '"'
    return PARAM_RE.sub(lit, sparql)


def all_of(draft_id: str) -> list[dict]:
    with D.db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM draft_queries WHERE draft_id=? ORDER BY name", (draft_id,))]
    for r in rows:
        r["params"] = params(r["sparql"])
    return rows


def get(draft_id: str, name: str) -> dict | None:
    return next((q for q in all_of(draft_id) if q["name"] == name), None)


def describe(draft_id: str) -> str:
    """The section describe_schema adds for a client: what each saved query answers and what it needs."""
    qs = [q for q in all_of(draft_id) if not q["error"]]
    if not qs:
        return ""
    L = ["", "## Saved queries (checked by a steward: when one fits the question, run it with run_saved_query instead of writing your own)"]
    for q in qs:
        args = "(" + ", ".join(q["params"]) + ")" if q["params"] else "()"
        L.append(f"- {q['name']}{args}: {q['description']}")
    return "\n".join(L) + "\n"
