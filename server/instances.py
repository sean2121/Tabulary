"""Instances of a class: the first rows of its table, read live (read-only) from the database the draft was made from."""
from __future__ import annotations

import json

from serve import db as DB
from server import drafts as D
from server import metrics as M

LIMIT = 100


def rows(draft_id: str, table: str) -> dict:
    """{"columns": [{"name", "pk"}], "rows": [[text]], "truncated": bool} or {"error": message}."""
    try:
        conninfo, env, schema = M._connection(draft_id)
        name = M._sql_table(draft_id, table)
        cat = next(t for t in json.loads((D.WORK / draft_id / "catalog.json").read_text())["tables"] if t["name"] == name)
        pk = [c["name"] for c in cat["columns"] if c.get("pk")]
        q = DB.dialect(conninfo).q
        order = " ORDER BY " + ", ".join(q(c) for c in pk) if pk else ""  # by key, so the same rows come back each time
        cols, data = DB.query(conninfo, f"SELECT * FROM {q(name)}{order} LIMIT {LIMIT + 1}", DB.password_of(env), schema, 15, max_rows=LIMIT + 1)
    except ValueError as e:
        return {"error": str(e)}
    return {"columns": [{"name": c, "pk": c in pk} for c in cols], "rows": data[:LIMIT], "truncated": len(data) > LIMIT, "limit": LIMIT}
