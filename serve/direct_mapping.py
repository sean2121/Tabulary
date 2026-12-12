"""The Direct Mapping (W3C) of a scanned schema, in the form Ontop's bootstrap writes it: one mapping per table with
one data property per column, one per foreign key. Used for databases whose tables Ontop's own bootstrap does not
find (DuckDB); the rest of the pipeline reads the result exactly like a bootstrapped boot.obda.
"""
from __future__ import annotations

BOOT = "urn:buo:boot:/"
XSD = [("bool", "boolean"), ("timestamp", "dateTime"), ("datetime", "dateTime"), ("date", "date"), ("time", "time"),
       ("hugeint", "integer"), ("bigint", "integer"), ("smallint", "integer"), ("tinyint", "integer"), ("int", "integer"),
       ("decimal", "decimal"), ("numeric", "decimal"), ("double", "double"), ("float", "double"), ("real", "double")]


def xsd(db_type: str) -> str:
    t = db_type.lower()
    return next((x for key, x in XSD if t.startswith(key) or (key in ("int",) and t in ("integer", "ubigint", "uinteger", "usmallint", "utinyint"))), "string")


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _subject(t: dict, alias: str = "") -> str:
    """IRI template from the primary key; a blank node over all columns when there is none (as Ontop does)."""
    if t["pk"]:
        return "<" + BOOT + t["name"] + "/" + ";".join(f"{c}={{{alias}{c}}}" for c in t["pk"]) + ">"
    return "_:ontop-bnode-" + t["name"] + "/".join(f"{{{alias}{c['name']}}}" for c in t["columns"])


def write(catalog: dict, path) -> None:
    tables = {t["name"]: t for t in catalog["tables"]}
    L = ["[PrefixDeclaration]", "rdf:\t\thttp://www.w3.org/1999/02/22-rdf-syntax-ns#", "rdfs:\t\thttp://www.w3.org/2000/01/rdf-schema#",
         "owl:\t\thttp://www.w3.org/2002/07/owl#", "xsd:\t\thttp://www.w3.org/2001/XMLSchema#", "obda:\t\thttps://w3id.org/obda/vocabulary#", "",
         "[MappingDeclaration] @collection [["]
    n = 0
    for t in tables.values():
        n += 1
        po = [f"a <{BOOT}{t['name']}>"] + [f"<{BOOT}{t['name']}#{c['name']}> {{{c['name']}}}^^xsd:{xsd(c['type'])}" for c in t["columns"]]
        L += [f"mappingId\tMAPPING-ID{n}", f"target\t\t{_subject(t)} " + " ; ".join(po) + " . ", f"source\t\tSELECT * FROM {_q(t['name'])}", ""]
    for t in tables.values():
        for fk in t["fks"]:
            r = tables.get(fk["ref_table"])
            if fk.get("inferred") or not r or not t["pk"] or not r["pk"]:
                continue  # inferred relations are added later by the pipeline; a relation needs an IRI on both ends
            n += 1
            a, b = t["name"] + "_", r["name"] + "_"
            sel = [f"{_q(t['name'])}.{_q(c)} AS {_q(a + c)}" for c in t["pk"]] + [f"{_q(r['name'])}.{_q(c)} AS {_q(b + c)}" for c in r["pk"]]
            cond = [f"{_q(t['name'])}.{_q(c)} = {_q(r['name'])}.{_q(rc)}" for c, rc in zip(fk["columns"], fk["ref_columns"])]
            L += [f"mappingId\tMAPPING-ID{n}", f"target\t\t{_subject(t, a)} <{BOOT}{t['name']}#ref-{';'.join(fk['columns'])}> {_subject(r, b)} . ",
                  f"source\t\tSELECT {', '.join(sel)} FROM {_q(t['name'])}, {_q(r['name'])} WHERE {' AND '.join(cond)}", ""]
    L[-1:] = ["]]", ""] if L[-1] == "" else ["]]", ""]
    with open(path, "w") as f:
        f.write("\n".join(L))
