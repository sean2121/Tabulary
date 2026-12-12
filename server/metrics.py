"""Metrics: named calculations that belong to a class ("Gross Margin % = (net sales - cost) / net sales").

A class or property says what a word means; a metric fixes how a number is computed, so every client uses the same
formula instead of inventing one per question. A metric is a draft item of kind "metric":

  name / label / comment   as for any other term
  detail.expression        one SQL aggregate expression over the table of its class, column names unqualified:
                           (SUM(net_sales_amount) - SUM(cost_amount)) / NULLIF(SUM(net_sales_amount), 0)
  detail.sample            its value over all rows when it was last checked (shown to the reviewer)

The client supplies the slicing (WHERE, GROUP BY, joins to other classes); the expression stays as approved.
Metrics come from a steward: typed into the form under a class, or proposed by the LLM on request (server/requests.py).
They are exported only when approved. One table per metric for now: a formula that needs columns of several tables
(inventory turns = cost of sales / stock value) is not expressible yet.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from serve import sql as S
from server import drafts as D
from server import env as E

router = APIRouter()
templates = D.templates

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_NOT_AN_EXPRESSION = re.compile(r"\b(select|from|join|union|intersect|except|into|where|group|order|limit)\b", re.IGNORECASE)
_AGGREGATE = re.compile(r"\b(sum|count|avg|min|max|bool_and|bool_or|every|stddev\w*|var_\w+|variance|percentile_\w+|mode|corr|regr_\w+)\s*\(", re.IGNORECASE)


def clean_expression(expr: str) -> str:
    """The expression without comments and trailing ';', or ValueError with a message for the steward."""
    s = S._strip_comments(expr or "").strip().rstrip(";").strip()
    if not s:
        raise ValueError("the expression is empty")
    S.check("SELECT " + s)  # one statement, no write keywords
    bare = re.sub(r"'(?:[^']|'')*'", "''", s)
    bare = re.sub(r'"[^"]*"', '""', bare)
    m = _NOT_AN_EXPRESSION.search(bare)
    if m:
        raise ValueError(f"a metric is one expression over the table of its class, not a query ({m.group(0).upper()} found); the client adds WHERE and GROUP BY")
    if not _AGGREGATE.search(bare):
        raise ValueError("a metric must aggregate rows: use SUM, COUNT, AVG, MIN or MAX")
    return s


def _connection(draft_id: str) -> tuple[str, dict, str]:
    """(conninfo without password, child-process environment, schema) of the database a draft was made from."""
    with D.db() as c:
        d = c.execute("SELECT conninfo, connection_id, schema_name FROM drafts WHERE id=?", (draft_id,)).fetchone()
    if not d:
        raise ValueError("draft not found")
    if d["connection_id"]:
        from server import connections as C
        try:
            saved = C.get(d["connection_id"])
        except HTTPException:
            raise ValueError("the connection this draft was made from no longer exists") from None
        try:
            return C.conninfo(saved), C.pg_env(saved), d["schema_name"]
        except RuntimeError as e:
            raise ValueError(str(e)) from None
    ci, pw = E.split_password(d["conninfo"] or "")
    return ci, E.pg_env(pw if pw is not None else os.environ.get("PGPASSWORD") or os.environ.get("DEMO_DB_PASSWORD")), d["schema_name"]


def _sql_table(draft_id: str, table: str) -> str:
    """Table name as the database spells it (draft items keep it upper-cased)."""
    try:
        tables = json.loads((D.WORK / draft_id / "catalog.json").read_text())["tables"]
    except (OSError, ValueError, KeyError):
        tables = []
    name = next((t["name"] for t in tables if t["name"].upper() == table.upper()), None)
    if not name:
        raise ValueError(f"table {table.lower()} is not part of this draft")
    return name


def evaluate(draft_id: str, table: str, expression: str) -> str:
    """Run the expression over all rows of the table (read-only) and return its value: proves it is valid SQL
    for this table and gives the reviewer a number to recognise."""
    s = clean_expression(expression)
    conninfo, env, schema = _connection(draft_id)
    t = '"' + _sql_table(draft_id, table).replace('"', '""') + '"'
    try:
        res = S.run(conninfo, f"SELECT ({s}) AS value FROM {t}", schema, limit=1, env=env)
    except ValueError as e:
        raise ValueError(str(e).strip().splitlines()[0].removeprefix("ERROR:").strip() or "the database rejected the expression") from None
    v = res["rows"][0][0] if res["rows"] else ""
    try:
        return f"{float(v):.6g}"
    except ValueError:
        return v[:40] or "NULL"


def insert(c: sqlite3.Connection, draft_id: str, table: str, name: str, label: str, comment: str, expression: str, sample: str, source: str) -> None:
    """Add (or replace, by name within the table) an approved metric using an open database connection."""
    key = f"{table}#{name.upper()}"
    detail = json.dumps({"expression": expression, "sample": sample, "source": source}, ensure_ascii=False)
    existing = c.execute("SELECT id FROM draft_items WHERE draft_id=? AND key=? AND kind='metric'", (draft_id, key)).fetchone()
    if existing:
        c.execute("UPDATE draft_items SET name=?, label=?, comment=?, detail=?, status='approved', decided_name=NULL, decided_label=NULL, decided_comment=NULL, decided_at=? WHERE id=?",
                  (name, label, comment, detail, D.now(), existing["id"]))
    else:
        c.execute("INSERT INTO draft_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (str(uuid.uuid4()), draft_id, "metric", table, key, json.dumps({"metric": True}), name, label, comment, None, detail, "approved", None, None, None, D.now()))


def name_problem(c: sqlite3.Connection, draft_id: str, table: str, name: str) -> str | None:
    """Why this name cannot be used for a metric of this table, or None. Terms share one namespace in the export."""
    if not NAME_RE.match(name or ""):
        return "the name must be an identifier: letters, digits and underscore, starting with a letter (grossMarginPct)"
    key = f"{table}#{name.upper()}"
    clash = c.execute("SELECT kind FROM draft_items WHERE draft_id=? AND status != 'rejected' AND lower(COALESCE(decided_name, name)) = lower(?) AND key != ? LIMIT 1",
                      (draft_id, name, key)).fetchone()
    return f"the name {name} is already used by a {D.KIND_WORDS.get(clash['kind'], clash['kind'])} in this draft" if clash else None


def add(draft_id: str, table: str, name: str, label: str, comment: str, expression: str, source: str = "steward") -> None:
    """Validate against the database and store. Raises ValueError with a message for the steward."""
    name = (name or "").strip()
    with D.db() as c:
        if not c.execute("SELECT 1 FROM draft_items WHERE draft_id=? AND kind='class' AND table_name=? AND key=table_name", (draft_id, table)).fetchone():
            raise ValueError("metrics belong to a class that has a table")
        problem = name_problem(c, draft_id, table, name)
    if problem:
        raise ValueError(problem)
    expr = clean_expression(expression)
    sample = evaluate(draft_id, table, expr)
    with D.db() as c:
        insert(c, draft_id, table, name, (label or "").strip(), (comment or "").strip(), expr, sample, source)


@router.post("/ui/drafts/{draft_id}/tables/{table}/metrics", response_class=HTMLResponse)
def ui_add(request: Request, draft_id: str, table: str, name: str = Form(""), label: str = Form(""), comment: str = Form(""), expression: str = Form(""),
           status: str = Form("all")):
    ctx_extra: dict = {}
    try:
        add(draft_id, table, name, label, comment, expression)
        from server import auth
        auth.record("metric.add", draft_id, table, name=name, label=label, comment=comment, expression=expression)
    except ValueError as e:  # keep what was typed and say what is wrong
        ctx_extra = {"metric_error": str(e), "metric_form": {"name": name, "label": label, "comment": comment, "expression": expression}}
    return templates.TemplateResponse(request, "draft_panel.html", {**D._panel_ctx(draft_id, status, table), **ctx_extra})
