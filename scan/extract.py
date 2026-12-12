#!/usr/bin/env python3
"""Scan: database -> catalog JSON (the Scan -> Model boundary). No LLM, deterministic extraction only.

Extracts: tables, columns (type / nullable), primary keys, foreign keys (composite, order preserved), column profiles
(rows / non-null / distinct / top values / min / max), and foreign keys the database does not declare but the data shows.
Works on every database serve/db.py knows (PostgreSQL, MySQL / MariaDB).
Usage: DB_PASSWORD=... python3 extract.py "kind=mysql host=HOST port=PORT dbname=DB user=USER" [--schema NAME] [--top 10] [--no-values] -o catalog.json
(the password comes from DB_PASSWORD or PGPASSWORD; keep it off the command line. PostgreSQL needs no kind=.)
  --no-values: skip top values / min / max (for deployments that must not show data values to an external LLM; counts are kept)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sqlalchemy import inspect  # noqa: E402

from serve import db as DB  # noqa: E402

# no min()/max() aggregate (uuid: none before PostgreSQL 17)
NO_MIN_MAX = {"json", "jsonb", "xml", "uuid", "bytea", "point", "line", "lseg", "box", "path", "polygon", "circle", "ARRAY", "USER-DEFINED",
              "blob", "tinyblob", "mediumblob", "longblob", "geometry", "binary", "varbinary", "bit"}


def run(conninfo: str, sql: str, timeout_s: int | None = None) -> list[dict]:
    try:
        return DB.records(conninfo, sql, timeout_s=timeout_s)
    except ValueError as e:
        sys.exit(str(e))


TYPE_FAMILY = {"text": "text", "character varying": "text", "character": "text", "integer": "int", "bigint": "int", "smallint": "int", "uuid": "uuid",
               "varchar": "text", "char": "text", "tinytext": "text", "mediumtext": "text", "longtext": "text", "int": "int", "mediumint": "int"}
MAX_FK_CANDIDATES = 400


def _norm(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _name_match(col: str, ref_table: str, ref_col: str) -> bool:
    """customer_id -> customers.id / customer.customer_id / dim_customer.cust_key: the column names the target."""
    c, p, t = _norm(col), _norm(ref_col), _norm(ref_table)
    stem = c
    for suffix in ("id", "key", "code", "no", "number", "cd"):
        if c.endswith(suffix) and len(c) > len(suffix):
            stem = c[: -len(suffix)]
            break
    return c == p or c.endswith(p) or (stem != c and len(stem) >= 3 and stem in t)


def infer_fks(conninfo: str, schema: str, tables: dict[str, dict]) -> int:
    """Find foreign keys the database does not declare, from the data: a column whose every value exists in the
    single-column primary key of another table. Added to the table's fks with an "inferred" note (they need a human
    to approve them). Coincidence guards: the types must match; integer columns also need a name that points at the
    target (small integers are subsets of every id column); text and uuid keys are distinctive enough on their own,
    but need at least two distinct values. A column with several possible targets takes the one its name points at,
    else the smallest."""
    targets = [(t, t["pk"][0]) for t in tables.values() if len(t["pk"]) == 1]
    cands = []
    for t in tables.values():
        declared = {c for fk in t["fks"] for c in fk["columns"]}
        for c in t["columns"]:
            fam = TYPE_FAMILY.get(c["type"].split("(")[0])
            st = c.get("stats") or {}
            if not fam or c["name"] in declared or (len(t["pk"]) == 1 and c["name"] == t["pk"][0]) or not st.get("distinct"):
                continue
            for rt, pk in targets:
                pc = next(x for x in rt["columns"] if x["name"] == pk)
                if rt is t or TYPE_FAMILY.get(pc["type"].split("(")[0]) != fam or st["distinct"] > (rt.get("rows") or 0):
                    continue
                named = _name_match(c["name"], rt["name"], pk)
                if fam == "int" and not named:
                    continue
                if fam != "int" and st["distinct"] < 2 and not named:
                    continue
                cands.append((t, c, rt, pk, named))
    if not cands:
        return 0
    cands.sort(key=lambda x: not x[4])  # when there are too many, the ones with a name match are checked first
    cands = cands[:MAX_FK_CANDIDATES]
    q = DB.dialect(conninfo).q
    parts = [f"SELECT {i} AS i, count(*) AS missing FROM (SELECT DISTINCT {q(c['name'])} AS v FROM {q(schema)}.{q(t['name'])} WHERE {q(c['name'])} IS NOT NULL) d "
             f"WHERE NOT EXISTS (SELECT 1 FROM {q(schema)}.{q(rt['name'])} r WHERE r.{q(pk)} = d.v)"
             for i, (t, c, rt, pk, _) in enumerate(cands)]
    ok = {int(r["i"]) for r in run(conninfo, " UNION ALL ".join(parts), timeout_s=120) if r.get("missing") == "0"}
    best: dict[tuple[str, str], tuple] = {}
    for i in sorted(ok):
        t, c, rt, pk, named = cands[i]
        cur = best.get((t["name"], c["name"]))
        if cur is None or (named, -(rt.get("rows") or 0)) > (cur[4], -(cur[2].get("rows") or 0)):
            best[(t["name"], c["name"])] = cands[i]
    for t, c, rt, pk, named in best.values():
        t["fks"].append({"columns": [c["name"]], "ref_table": rt["name"], "ref_columns": [pk],
                         "inferred": {"distinct": c["stats"]["distinct"], "name_match": named}})
        c["fk"], c["fk_inferred"] = True, True
    return len(best)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("conninfo")
    ap.add_argument("--schema", default=None, help="default: public (PostgreSQL) or the connected database (MySQL)")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--no-values", action="store_true")
    ap.add_argument("--no-infer-fks", action="store_true", help="do not look for undeclared foreign keys in the data")
    ap.add_argument("-o", "--out", default="catalog.json")
    a = ap.parse_args()
    d = DB.dialect(a.conninfo)
    q, txt = d.q, d.txt
    schema = a.schema or d.default_schema(DB.parse(a.conninfo))
    sch = schema.replace("'", "''")

    cols = run(a.conninfo, f"""
        SELECT table_name AS table_name, column_name AS column_name, ordinal_position AS ordinal_position, data_type AS data_type,
               character_maximum_length AS character_maximum_length, numeric_precision AS numeric_precision, numeric_scale AS numeric_scale, is_nullable AS is_nullable
        FROM information_schema.columns WHERE table_schema='{sch}' ORDER BY table_name, ordinal_position""")

    tables: dict[str, dict] = {}
    for c in cols:
        t = tables.setdefault(c["table_name"], {"name": c["table_name"], "columns": [], "pk": [], "fks": [], "rows": 0})
        ty = c["data_type"].lower()  # DuckDB reports VARCHAR, INTEGER; everything below compares lower-case names
        ty = ty.split("(")[0] if ty.startswith(("decimal(", "numeric(")) else ty  # DuckDB puts the precision into the name; it is added below
        if c["character_maximum_length"] and int(c["character_maximum_length"]) < 65535:
            ty += f"({c['character_maximum_length']})"
        elif ty in ("numeric", "decimal") and c["numeric_precision"]:
            ty += f"({c['numeric_precision']},{c['numeric_scale'] or 0})"
        t["columns"].append({"name": c["column_name"], "type": ty, "nullable": c["is_nullable"] == "YES", "pk": False, "fk": False})
    # keys through the driver's own catalog reader: the same call on every database, composite keys in declared order
    try:
        if d.kind == "duckdb":  # its SQLAlchemy driver cannot read keys; DuckDB's own catalog function can
            import ast
            for r in run(a.conninfo, f"""SELECT table_name AS t, constraint_type AS k, constraint_column_names AS cols, referenced_table AS rt, referenced_column_names AS rcols
                                         FROM duckdb_constraints() WHERE schema_name = '{sch}' AND constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')"""):
                if r["t"] not in tables:
                    continue
                if r["k"] == "PRIMARY KEY":
                    tables[r["t"]]["pk"] = list(ast.literal_eval(r["cols"]))
                else:
                    tables[r["t"]]["fks"].append({"columns": list(ast.literal_eval(r["cols"])), "ref_table": r["rt"], "ref_columns": list(ast.literal_eval(r["rcols"]))})
            for t in tables.values():
                t["fks"].sort(key=lambda f: (f["ref_table"], f["columns"]))
        else:
          with DB.connect(a.conninfo, schema=schema) as conn:
            insp = inspect(conn)
            for t in tables.values():
                t["pk"] = list(insp.get_pk_constraint(t["name"], schema=schema).get("constrained_columns") or [])
                for fk in insp.get_foreign_keys(t["name"], schema=schema):
                    if fk.get("referred_schema") in (None, schema):
                        t["fks"].append({"columns": list(fk["constrained_columns"]), "ref_table": fk["referred_table"], "ref_columns": list(fk["referred_columns"])})
                t["fks"].sort(key=lambda f: (f["ref_table"], f["columns"]))
    except Exception as e:  # noqa: BLE001
        sys.exit(DB.error_text(e))
    for t in tables.values():
        fkcols = {c for fk in t["fks"] for c in fk["columns"]}
        for c in t["columns"]:
            c["pk"] = c["name"] in t["pk"]
            c["fk"] = c["name"] in fkcols

    lit = lambda s: "'" + s.replace("'", "''") + "'"  # noqa: E731
    # Profile: one query for the counts, one for the top values (large production tables should use TABLESAMPLE per column)
    parts = []
    for t in tables.values():
        for c in t["columns"]:
            col = f"{q(t['name'])}.{q(c['name'])}"
            ty = c["type"].split("(")[0]
            null = txt("NULL")
            if a.no_values or ty in NO_MIN_MAX:
                mm = f"{null} AS min, {null} AS max"
            elif ty == "boolean" and d.bool_minmax(col):  # Postgres has no min(boolean)
                lo, hi = d.bool_minmax(col)
                mm = f"{txt(lo)} AS min, {txt(hi)} AS max"
            else:
                mm = f"{txt(f'min({col})')} AS min, {txt(f'max({col})')} AS max"
            parts.append(f"SELECT {lit(t['name'])} t, {lit(c['name'])} c, count(*) n, count({col}) nn, count(distinct {col}) nd, {mm} FROM {q(schema)}.{q(t['name'])}")
    for r in run(a.conninfo, " UNION ALL ".join(parts)) if parts else []:
        t = tables[r["t"]]
        t["rows"] = int(r["n"])
        c = next(x for x in t["columns"] if x["name"] == r["c"])
        c["stats"] = {"non_null": int(r["nn"]), "distinct": int(r["nd"]), "min": r["min"] or None, "max": r["max"] or None, "top": []}
    if not a.no_values:
        parts = []
        for t in tables.values():
            for c in t["columns"]:
                col = f"{q(t['name'])}.{q(c['name'])}"
                if c["type"].split("(")[0] in NO_MIN_MAX:
                    continue
                parts.append(f"(SELECT {lit(t['name'])} t, {lit(c['name'])} c, {txt(col)} v, count(*) n FROM {q(schema)}.{q(t['name'])} WHERE {col} IS NOT NULL GROUP BY {txt(col)} ORDER BY n DESC, v LIMIT {a.top})")
        for r in run(a.conninfo, " UNION ALL ".join(parts)) if parts else []:
            c = next(x for x in tables[r["t"]]["columns"] if x["name"] == r["c"])
            c["stats"]["top"].append([r["v"], int(r["n"])])

    inferred = 0
    if not a.no_infer_fks:
        try:
            inferred = infer_fks(a.conninfo, schema, tables)
        except SystemExit as e:  # a failed or slow inclusion query must not cost the whole scan
            print(f"foreign-key inference skipped: {str(e).strip().splitlines()[-1] if str(e).strip() else 'query failed'}", file=sys.stderr)

    cat = {"source": {"kind": d.kind, "schema": schema, "values_included": not a.no_values}, "tables": list(tables.values())}
    with open(a.out, "w") as f:
        json.dump(cat, f, ensure_ascii=False, indent=1)
    print(f"catalog: {len(tables)} tables, {sum(len(t['columns']) for t in tables.values())} columns, {sum(len(t['fks']) for t in tables.values())} fks ({inferred} inferred) → {a.out}")


if __name__ == "__main__":
    main()
