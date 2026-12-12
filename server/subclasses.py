"""Subclasses added by hand: the rows of a class's table where one column holds one value ("storage_class = FROZEN"
-> FrozenProduct). The same thing the LLM proposes from column values and the ask box adds on request; here the
steward picks the column and the value. The value must occur in the database, so a typo cannot create an empty class.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from html import escape

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from serve import db as DB
from server import drafts as D
from server import metrics as M

router = APIRouter()
templates = D.templates


def _table(draft_id: str, table: str) -> dict:
    try:
        tables = json.loads((D.WORK / draft_id / "catalog.json").read_text())["tables"]
    except (OSError, ValueError, KeyError):
        tables = []
    t = next((t for t in tables if t["name"].upper() == table.upper()), None)
    if not t:
        raise ValueError(f"table {table.lower()} is not part of this draft")
    return t


def columns(draft_id: str, table: str) -> list[str]:
    try:
        return [c["name"] for c in _table(draft_id, table)["columns"]]
    except ValueError:
        return []


def _column(t: dict, column: str) -> str:
    col = next((c["name"] for c in t["columns"] if c["name"].lower() == (column or "").strip().lower()), None)
    if not col:
        raise ValueError(f"{t['name']} has no column {column}" if (column or "").strip() else "choose the column whose value selects the subclass")
    return col


def values(draft_id: str, table: str, column: str, limit: int = 50) -> list[tuple[str, str]]:
    """(value, row count) of a column, most frequent first: what the steward chooses from."""
    t = _table(draft_id, table)
    col = _column(t, column)
    conninfo, env, schema = M._connection(draft_id)
    q = DB.dialect(conninfo).q
    _, rows = DB.query(conninfo, f"SELECT {q(col)}, count(*) FROM {q(t['name'])} WHERE {q(col)} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {int(limit)}",
                       DB.password_of(env), schema, 15)
    return [(r[0], r[1]) for r in rows]


def insert(c: sqlite3.Connection, model: dict, draft_id: str, table: str, column: str, value: str, name: str, label: str, comment: str, source: str) -> None:
    """Write the subclass into the model and the draft items, approved. An existing item for the same value is replaced."""
    key = f"{table}={value}"
    parent_name = model["classes"].get(table, {}).get("name", table)
    model["classes"][key] = {"name": name, "label": label, "comment": comment, "parent": table,
                             "kind": "value_subclass", "filter": [column.upper(), value], "confidence": None}
    detail = json.dumps({"kind": "value subclass", "where": f"{column.upper()} = '{value}'", "parent": parent_name, "source": source})
    existing = c.execute("SELECT id FROM draft_items WHERE draft_id=? AND key=?", (draft_id, key)).fetchone()
    if existing:
        c.execute("UPDATE draft_items SET name=?, label=?, comment=?, detail=?, status='approved', decided_name=NULL, decided_label=NULL, decided_comment=NULL, decided_at=? WHERE id=?",
                  (name, label, comment, detail, D.now(), existing["id"]))
    else:
        c.execute("INSERT INTO draft_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (str(uuid.uuid4()), draft_id, "subclass", table, key, json.dumps({"class": key}), name, label, comment,
                   None, detail, "approved", None, None, None, D.now()))


def add(draft_id: str, table: str, column: str, value: str, name: str, label: str, comment: str) -> None:
    """Validate, check that the value occurs, and store. Raises ValueError with a message for the steward."""
    t = _table(draft_id, table)
    col = _column(t, column)
    value, name, tu = (value or "").strip(), (name or "").strip(), table.upper()
    if not value:
        raise ValueError("give the value that selects the subclass")
    if not M.NAME_RE.match(name):
        raise ValueError("the name must be an identifier: letters, digits and underscore, starting with a letter (FrozenProduct)")
    with D.db() as c:
        row = c.execute("SELECT name, decided_name, status FROM draft_items WHERE draft_id=? AND key=? AND status != 'rejected'", (draft_id, f"{tu}={value}")).fetchone()
        if row:
            raise ValueError(f"a subclass for the value {value} is already in the draft as {row['decided_name'] or row['name']} ({row['status']}): edit that row instead")
        clash = c.execute("SELECT kind FROM draft_items WHERE draft_id=? AND status != 'rejected' AND lower(COALESCE(decided_name, name)) = lower(?) LIMIT 1", (draft_id, name)).fetchone()
        if clash:
            word = D.KIND_WORDS.get(clash["kind"], clash["kind"])
            raise ValueError(f"the name {name} is already used by {'an' if word[0] in 'aeiou' else 'a'} {word} in this draft")
    conninfo, env, schema = M._connection(draft_id)
    q = DB.dialect(conninfo).q
    lit = "'" + value.replace("'", "''") + "'"
    _, rows = DB.query(conninfo, f"SELECT count(*) FROM {q(t['name'])} WHERE {q(col)} = {lit}", DB.password_of(env), schema, 15)
    if not int(rows[0][0]):
        raise ValueError(f"no row of {t['name']} has {col} = {value}: pick one of the values the column holds")
    with D.db() as c:
        model = json.loads(c.execute("SELECT model FROM drafts WHERE id=?", (draft_id,)).fetchone()["model"])
        insert(c, model, draft_id, tu, col, value, name, (label or "").strip(), (comment or "").strip(), f"added by a steward ({rows[0][0]} rows)")
        c.execute("UPDATE drafts SET model=? WHERE id=?", (json.dumps(model, ensure_ascii=False), draft_id))


@router.get("/ui/drafts/{draft_id}/tables/{table}/values", response_class=HTMLResponse)
def ui_values(draft_id: str, table: str, column: str = ""):
    """<option> list for the value field: the values of the chosen column with their row counts."""
    try:
        vals = values(draft_id, table, column)
    except ValueError:
        return HTMLResponse("")
    return HTMLResponse("".join(f'<option value="{escape(v)}">{escape(n)} rows</option>' for v, n in vals))


@router.post("/ui/drafts/{draft_id}/tables/{table}/subclasses", response_class=HTMLResponse)
def ui_add(request: Request, draft_id: str, table: str, column: str = Form(""), value: str = Form(""), name: str = Form(""), label: str = Form(""),
           comment: str = Form(""), status: str = Form("all")):
    extra: dict = {}
    try:
        add(draft_id, table, column, value, name, label, comment)
        from server import auth
        auth.record("subclass.add", draft_id, table, column=column, value=value, name=name, label=label, comment=comment)
    except ValueError as e:  # keep what was typed and say what is wrong
        extra = {"subclass_error": str(e), "subclass_form": {"column": column, "value": value, "name": name, "label": label, "comment": comment}}
    return templates.TemplateResponse(request, "draft_panel.html", {**D._panel_ctx(draft_id, status, table), **extra})
