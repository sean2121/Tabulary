"""Read-only SQL execution for the serve layer.

Defence in depth: the statement is checked before it is sent (one SELECT/WITH statement, no write keywords), and it
runs inside a READ ONLY transaction with a statement timeout and a row cap (serve/db.py), on any supported database.
"""
from __future__ import annotations

import re

from serve import db as DB

FORBIDDEN = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|copy|vacuum|analyze|call|do|lock|"
    r"refresh|cluster|reindex|comment|listen|notify|set|reset|show|begin|commit|rollback|savepoint|prepare|execute|"
    r"deallocate|discard|load|security|pg_sleep|pg_read_file|pg_read_binary_file|pg_ls_dir|lo_import|lo_export|dblink|"
    r"into|outfile|dumpfile|load_file|sleep|benchmark|handler|use|kill|flush|rename|replace)\b",
    re.IGNORECASE,
)


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--[^\n]*", " ", sql)


def check(sql: str) -> str:
    """Return the cleaned statement or raise ValueError with a message meant for the calling LLM."""
    s = _strip_comments(sql).strip().rstrip(";").strip()
    if not s:
        raise ValueError("empty statement")
    if ";" in s:
        raise ValueError("one statement at a time (';' found inside the statement)")
    if not re.match(r"^(select|with)\b", s, re.IGNORECASE):
        raise ValueError("only SELECT (or WITH ... SELECT) statements are allowed")
    # ignore keywords inside string literals and quoted identifiers
    bare = re.sub(r"'(?:[^']|'')*'", "''", s)
    bare = re.sub(r'"[^"]*"', '""', bare)
    bare = re.sub(r"`[^`]*`", "``", bare)
    bare = re.sub(r"\breplace\s*\(", "(", bare, flags=re.IGNORECASE)  # the string function, not the MySQL statement
    m = FORBIDDEN.search(bare)
    if m:
        raise ValueError(f"forbidden keyword in statement: {m.group(0)}")
    return s


def run(conninfo: str, sql: str, schema: str = "public", limit: int = 100, timeout_s: int = 15, env: dict | None = None) -> dict:
    """Execute a checked SELECT and return {"columns": [...], "rows": [[...]], "truncated": bool}.
    conninfo carries no password; env is a child-process style environment holding it (DB_PASSWORD or PGPASSWORD)."""
    s = check(sql)
    limit = max(1, min(int(limit), 1000))
    cols, data = DB.query(conninfo, f"SELECT * FROM ({s}) AS buo_q LIMIT {limit + 1}", DB.password_of(env), schema, timeout_s, max_rows=limit + 1)
    return {"columns": cols, "rows": data[:limit], "truncated": len(data) > limit}


def to_markdown(res: dict, limit: int) -> str:
    cols, rows = res["columns"], res["rows"]
    if not cols:
        return "(no columns)"
    if not rows:
        return "| " + " | ".join(cols) + " |\n" + "(0 rows)"
    L = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        L.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in r) + " |")
    L.append(f"({len(rows)} rows" + (f", truncated at limit {limit}; add a WHERE or aggregate instead of raising the limit" if res["truncated"] else "") + ")")
    return "\n".join(L)
