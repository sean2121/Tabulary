"""Relations added by hand: an object property from this class to another, over columns the steward names.

The database declares some relations as foreign keys and the scan infers others from the data. Everything else
(a key nobody declared, a column whose values only partly match, a link the scan had no reason to try) is typed
into the form under a class, or asked of the LLM (server/requests.py). Either way it is the same draft item:
kind "objprop", key "TABLE.COLS -> TARGET", backed by an entry in the draft model with "manual": {"ref_cols"}, from
which the mapping builds the target IRI.

The target columns must be the target's primary key: the IRI of a target row is built from its key, so a link
through any other column would point at IRIs that do not exist.
"""
from __future__ import annotations

import json
import sqlite3
import uuid

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from serve import db as DB
from serve import sql as S
from server import drafts as D
from server import metrics as M

router = APIRouter()
templates = D.templates


def _catalog(draft_id: str) -> dict[str, dict]:
    try:
        tables = json.loads((D.WORK / draft_id / "catalog.json").read_text())["tables"]
    except (OSError, ValueError, KeyError):
        tables = []
    return {t["name"].upper(): t for t in tables}


def _pk(t: dict) -> list[str]:
    return list(t.get("pk") or [c["name"] for c in t["columns"] if c.get("pk")])


def targets(draft_id: str, table: str) -> dict:
    """What the form offers: this table's columns and the classes a relation can point at (those with a primary key)."""
    cat = _catalog(draft_id)
    with D.db() as c:
        names = {r["table_name"]: r["decided_name"] or r["name"] for r in c.execute(
            "SELECT table_name, name, decided_name FROM draft_items WHERE draft_id=? AND kind='class' AND key=table_name AND status != 'rejected'", (draft_id,))}
    me = cat.get(table.upper())
    return {"columns": [c["name"] for c in me["columns"]] if me else [],
            "targets": [{"table": tu, "name": names[tu], "pk": _pk(t)} for tu, t in sorted(cat.items(), key=lambda kv: names.get(kv[0], "").lower()) if tu in names and _pk(t)]}


def check(draft_id: str, table_sql: str, cols: list[str], ref_sql: str, ref_cols: list[str]) -> dict:
    """How the link holds in the data: rows that have a value, and rows whose value has no target row.
    Compared as text, because that is how the mapping builds the target IRI."""
    conninfo, env, schema = M._connection(draft_id)
    q, txt = DB.dialect(conninfo).q, DB.dialect(conninfo).txt
    has = " AND ".join(f"t.{q(a)} IS NOT NULL" for a in cols)
    on = " AND ".join(f"{txt('r.' + q(b))} = {txt('t.' + q(a))}" for a, b in zip(cols, ref_cols))
    sql = (f"SELECT count(*) FILTER (WHERE {has}) AS with_value, "
           f"count(*) FILTER (WHERE {has} AND NOT EXISTS (SELECT 1 FROM {q(ref_sql)} r WHERE {on})) AS unmatched FROM {q(table_sql)} t")
    try:
        res = S.run(conninfo, sql, schema, limit=1, env=env)
    except ValueError as e:
        raise ValueError(str(e).strip().splitlines()[0].removeprefix("ERROR:").strip() or "the database rejected the check") from None
    with_value, unmatched = (int(x or 0) for x in res["rows"][0])
    return {"with_value": with_value, "unmatched": unmatched}


def insert(c: sqlite3.Connection, model: dict, draft_id: str, table: str, cols: list[str], ref_table: str, ref_cols: list[str],
           name: str, label: str, comment: str, source: str, checked: str | None = None) -> None:
    """Add (or replace, by columns and target) an approved relation. model is the draft model; the caller stores it."""
    ref_t = ref_table.upper()
    key = f"{table}.{','.join(x.upper() for x in cols)} -> {ref_t}"
    model["objprops"].append({"table": table, "cols": [x.upper() for x in cols], "name": name, "label": label, "comment": comment,
                              "domain_t": table, "range_t": ref_t, "join": None, "manual": {"ref_cols": [x.upper() for x in ref_cols]}, "confidence": None})
    idx = len(model["objprops"]) - 1
    detail = {"domain": model["classes"].get(table, {}).get("name", table), "range": model["classes"].get(ref_t, {}).get("name", ref_t), "join": False, "source": source,
              "on": " AND ".join(f"{table.lower()}.{a} = {ref_table}.{b}" for a, b in zip(cols, ref_cols))}
    if checked:
        detail["checked"] = checked
    existing = c.execute("SELECT id FROM draft_items WHERE draft_id=? AND key=?", (draft_id, key)).fetchone()
    if existing:
        c.execute("UPDATE draft_items SET ref=?, name=?, label=?, comment=?, detail=?, status='approved', decided_name=NULL, decided_label=NULL, decided_comment=NULL, decided_at=? WHERE id=?",
                  (json.dumps({"objprop": idx}), name, label, comment, json.dumps(detail, ensure_ascii=False), D.now(), existing["id"]))
    else:
        c.execute("INSERT INTO draft_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (str(uuid.uuid4()), draft_id, "objprop", table, key, json.dumps({"objprop": idx}), name, label, comment, None,
                   json.dumps(detail, ensure_ascii=False), "approved", None, None, None, D.now()))


def add(draft_id: str, table: str, columns: str, ref_table: str, name: str, label: str, comment: str) -> None:
    """Validate against the scan and the data, then store. Raises ValueError with a message for the steward."""
    cat = _catalog(draft_id)
    me, ref = cat.get(table.upper()), cat.get((ref_table or "").upper())
    if not me:
        raise ValueError(f"table {table.lower()} is not part of this draft")
    if not ref:
        raise ValueError("choose the class the relation points at")
    typed = [x.strip() for x in (columns or "").split(",") if x.strip()]
    if not typed:
        raise ValueError("name the column that holds the other class's key")
    known = {c["name"].lower(): c["name"] for c in me["columns"]}
    missing = [x for x in typed if x.lower() not in known]
    if missing:
        raise ValueError(f"{me['name']} has no column {', '.join(missing)}")
    cols, ref_cols = [known[x.lower()] for x in typed], _pk(ref)
    if not ref_cols:
        raise ValueError(f"{ref['name']} has no primary key, so its rows have no identifier a relation could point at")
    if len(cols) != len(ref_cols):
        raise ValueError(f"the key of {ref['name']} is ({', '.join(ref_cols)}): give {len(ref_cols)} column{'s' if len(ref_cols) > 1 else ''} in that order, separated by commas")
    name = (name or "").strip()
    if not M.NAME_RE.match(name):
        raise ValueError("the name must be an identifier: letters, digits and underscore, starting with a letter (shipsTo)")
    tu, ru = table.upper(), ref["name"].upper()
    key = f"{tu}.{','.join(x.upper() for x in cols)} -> {ru}"
    with D.db() as c:
        row = c.execute("SELECT name, decided_name, status FROM draft_items WHERE draft_id=? AND key=?", (draft_id, key)).fetchone()
        if row:
            raise ValueError(f"this relation is already in the draft as {row['decided_name'] or row['name']} ({row['status']}): edit that row instead")
        # one property name may serve several classes (one property, several domains), but not two things of one class, and not a class or a metric
        clash = c.execute("SELECT kind, table_name FROM draft_items WHERE draft_id=? AND status != 'rejected' AND lower(COALESCE(decided_name, name)) = lower(?) "
                          "AND (kind NOT IN ('objprop') OR table_name = ?) LIMIT 1", (draft_id, name, tu)).fetchone()
        if clash:
            word = D.KIND_WORDS.get(clash["kind"], clash["kind"])
            raise ValueError(f"the name {name} is already used by {'an' if word[0] in 'aeiou' else 'a'} {word}" + (" of this class" if clash["table_name"] == tu else " in this draft"))
    res = check(draft_id, me["name"], cols, ref["name"], ref_cols)
    if not res["with_value"]:
        raise ValueError(f"{', '.join(cols)} is empty in every row of {me['name']}: nothing to link")
    if res["unmatched"] == res["with_value"]:
        raise ValueError(f"no value of {me['name']}.{', '.join(cols)} exists in {ref['name']}.{', '.join(ref_cols)}: these columns do not refer to that class")
    checked = (f"{res['with_value']} rows link to {ref['name']}" if not res["unmatched"]
               else f"{res['with_value'] - res['unmatched']} of {res['with_value']} rows link to {ref['name']}; {res['unmatched']} have a value with no row there")
    with D.db() as c:
        model = json.loads(c.execute("SELECT model FROM drafts WHERE id=?", (draft_id,)).fetchone()["model"])
        insert(c, model, draft_id, tu, cols, ref["name"], ref_cols, name, (label or "").strip(), (comment or "").strip(), "added by a steward (no foreign key in the database)", checked)
        c.execute("UPDATE drafts SET model=? WHERE id=?", (json.dumps(model, ensure_ascii=False), draft_id))


@router.post("/ui/drafts/{draft_id}/tables/{table}/relations", response_class=HTMLResponse)
def ui_add(request: Request, draft_id: str, table: str, columns: str = Form(""), ref_table: str = Form(""), name: str = Form(""), label: str = Form(""),
           comment: str = Form(""), status: str = Form("all")):
    extra: dict = {}
    try:
        add(draft_id, table, columns, ref_table, name, label, comment)
        from server import auth
        auth.record("relation.add", draft_id, table, columns=columns, ref_table=ref_table, name=name, label=label, comment=comment)
    except ValueError as e:  # keep what was typed and say what is wrong
        extra = {"relation_error": str(e), "relation_form": {"columns": columns, "ref_table": ref_table, "name": name, "label": label, "comment": comment}}
    return templates.TemplateResponse(request, "draft_panel.html", {**D._panel_ctx(draft_id, status, table), **extra})
