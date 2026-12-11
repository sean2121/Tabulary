#!/usr/bin/env python3
"""Scan: Postgres -> catalog JSON (the Scan -> Model boundary). No LLM, deterministic extraction only.

Extracts: tables, columns (type / nullable), primary keys, foreign keys (composite, order preserved), column profiles (rows / non-null / distinct / top values / min / max).
Calls psql via subprocess (no Python database driver needed). Swapping in psycopg later keeps the same catalog format.
Usage: PGPASSWORD=... python3 extract_pg.py "host=HOST port=PORT dbname=DB user=USER" [--schema public] [--top 10] [--no-values] -o catalog.json
(libpq reads the password from PGPASSWORD or ~/.pgpass; keep it off the command line)
  --no-values: skip top values / min / max (for deployments that must not show data values to an external LLM; counts are kept)
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import subprocess
import sys


NO_MIN_MAX = {"json", "jsonb", "xml", "uuid", "bytea", "point", "line", "lseg", "box", "path", "polygon", "circle", "ARRAY", "USER-DEFINED"}  # no min()/max() aggregate (uuid: none before PostgreSQL 17)


def psql(conninfo: str, sql: str, pre: str | None = None) -> list[dict]:
    """pre: a session setting to run first (same connection); -q keeps its command tag out of the CSV."""
    r = subprocess.run(["psql", conninfo, "-q", "--csv", "-v", "ON_ERROR_STOP=1", *(["-c", pre] if pre else []), "-c", sql], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(r.stderr)
    return list(csv.DictReader(io.StringIO(r.stdout)))


def pg_array(s: str) -> list[str]:
    s = s.strip()
    return [x.strip('"') for x in s[1:-1].split(",")] if s.startswith("{") and len(s) > 2 else []


def q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


TYPE_FAMILY = {"text": "text", "character varying": "text", "character": "text", "integer": "int", "bigint": "int", "smallint": "int", "uuid": "uuid"}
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
    lit = lambda s: "'" + s.replace("'", "''") + "'"  # noqa: E731
    parts = [f"SELECT {i} AS i, count(*) AS missing FROM (SELECT DISTINCT {q(c['name'])} AS v FROM {q(schema)}.{q(t['name'])} WHERE {q(c['name'])} IS NOT NULL) d "
             f"WHERE NOT EXISTS (SELECT 1 FROM {q(schema)}.{q(rt['name'])} r WHERE r.{q(pk)} = d.v)"
             for i, (t, c, rt, pk, _) in enumerate(cands)]
    ok = {int(r["i"]) for r in psql(conninfo, " UNION ALL ".join(parts), pre="SET statement_timeout = '120s'") if r.get("missing") == "0"}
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
    ap.add_argument("--schema", default="public")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--no-values", action="store_true")
    ap.add_argument("--no-infer-fks", action="store_true", help="do not look for undeclared foreign keys in the data")
    ap.add_argument("-o", "--out", default="catalog.json")
    a = ap.parse_args()
    sch = a.schema.replace("'", "''")

    cols = psql(a.conninfo, f"""
        SELECT table_name, column_name, ordinal_position, data_type, character_maximum_length, numeric_precision, numeric_scale, is_nullable
        FROM information_schema.columns WHERE table_schema='{sch}' ORDER BY table_name, ordinal_position""")
    keys = psql(a.conninfo, f"""
        SELECT con.contype, cl.relname AS table_name, coalesce(rcl.relname, '') AS ref_table,
               array_agg(a.attname ORDER BY k.ord) AS cols,
               array_agg(coalesce(ra.attname, '') ORDER BY k.ord) AS ref_cols
        FROM pg_constraint con
        JOIN pg_class cl ON cl.oid = con.conrelid
        JOIN pg_namespace ns ON ns.oid = cl.relnamespace
        LEFT JOIN pg_class rcl ON rcl.oid = con.confrelid
        CROSS JOIN LATERAL unnest(con.conkey, con.confkey) WITH ORDINALITY AS k(attnum, rattnum, ord)
        JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
        LEFT JOIN pg_attribute ra ON ra.attrelid = con.confrelid AND ra.attnum = k.rattnum
        WHERE con.contype IN ('p','f') AND ns.nspname = '{sch}'
        GROUP BY con.oid, con.contype, cl.relname, rcl.relname ORDER BY 2, 1""")

    tables: dict[str, dict] = {}
    for c in cols:
        t = tables.setdefault(c["table_name"], {"name": c["table_name"], "columns": [], "pk": [], "fks": [], "rows": 0})
        ty = c["data_type"]
        if c["character_maximum_length"]:
            ty += f"({c['character_maximum_length']})"
        elif ty == "numeric" and c["numeric_precision"]:
            ty += f"({c['numeric_precision']},{c['numeric_scale'] or 0})"
        t["columns"].append({"name": c["column_name"], "type": ty, "nullable": c["is_nullable"] == "YES", "pk": False, "fk": False})
    for k in keys:
        t = tables.get(k["table_name"])
        if not t:
            continue
        cs = pg_array(k["cols"])
        if k["contype"] == "p":
            t["pk"] = cs
        else:
            t["fks"].append({"columns": cs, "ref_table": k["ref_table"], "ref_columns": pg_array(k["ref_cols"])})
    for t in tables.values():
        fkcols = {c for fk in t["fks"] for c in fk["columns"]}
        for c in t["columns"]:
            c["pk"] = c["name"] in t["pk"]
            c["fk"] = c["name"] in fkcols

    # Profile: one query for the counts, one for the top values (large production tables should use TABLESAMPLE per column)
    parts = []
    for t in tables.values():
        for c in t["columns"]:
            col = f"{q(t['name'])}.{q(c['name'])}"
            ty = c["type"].split("(")[0]
            if a.no_values or ty in NO_MIN_MAX:
                mm = "NULL::text AS min, NULL::text AS max"
            elif ty == "boolean":  # Postgres has no min(boolean)
                mm = f"bool_and({col})::text AS min, bool_or({col})::text AS max"
            else:
                mm = f"min({col})::text AS min, max({col})::text AS max"
            parts.append(f"SELECT '{t['name']}' t, '{c['name']}' c, count(*) n, count({col}) nn, count(distinct {col}) nd, {mm} FROM {q(sch)}.{q(t['name'])}")
    for r in psql(a.conninfo, " UNION ALL ".join(parts)):
        t = tables[r["t"]]
        t["rows"] = int(r["n"])
        c = next(x for x in t["columns"] if x["name"] == r["c"])
        c["stats"] = {"non_null": int(r["nn"]), "distinct": int(r["nd"]), "min": r["min"] or None, "max": r["max"] or None, "top": []}
    if not a.no_values:
        parts = []
        for t in tables.values():
            for c in t["columns"]:
                col = f"{q(t['name'])}.{q(c['name'])}"
                parts.append(f"(SELECT '{t['name']}' t, '{c['name']}' c, {col}::text v, count(*) n FROM {q(sch)}.{q(t['name'])} WHERE {col} IS NOT NULL GROUP BY 3 ORDER BY 4 DESC, 3 LIMIT {a.top})")
        for r in psql(a.conninfo, " UNION ALL ".join(parts)):
            c = next(x for x in tables[r["t"]]["columns"] if x["name"] == r["c"])
            c["stats"]["top"].append([r["v"], int(r["n"])])

    inferred = 0
    if not a.no_infer_fks:
        try:
            inferred = infer_fks(a.conninfo, a.schema, tables)
        except SystemExit as e:  # a failed or slow inclusion query must not cost the whole scan
            print(f"foreign-key inference skipped: {str(e).strip().splitlines()[-1] if str(e).strip() else 'query failed'}", file=sys.stderr)

    cat = {"source": {"kind": "postgres", "schema": a.schema, "values_included": not a.no_values}, "tables": list(tables.values())}
    with open(a.out, "w") as f:
        json.dump(cat, f, ensure_ascii=False, indent=1)
    print(f"catalog: {len(tables)} tables, {sum(len(t['columns']) for t in tables.values())} columns, {sum(len(t['fks']) for t in tables.values())} fks ({inferred} inferred) → {a.out}")


if __name__ == "__main__":
    main()
