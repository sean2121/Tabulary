"""Entity linking: say that a draft term means the same as a term defined elsewhere, by its IRI. A steward types the
IRI on the term's row; for schema.org the draft's LLM can propose links (word match finds candidates, the LLM picks or
declines, a steward approves). Approved links are written to v1.ttl as skos:exactMatch / skos:closeMatch, which name
the correspondence without changing what a SPARQL query returns. Optional: a draft works the same without any link.
"""
from __future__ import annotations

import json
import re
import threading
import urllib.request
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from server import drafts as D

router = APIRouter()
templates = D.templates
el = D.el

SCHEMA_ORG_URL = "https://schema.org/version/latest/schemaorg-current-https.ttl"
VOCAB = D.DATA_DIR / "vocab"
SKOS = "http://www.w3.org/2004/02/skos/core#"
K = 6  # candidates shown to the LLM per term
IRI_RE = re.compile(r"^(https?://|urn:)[^\s<>\"{}|\\^`]+$")

with D.db() as _c:
    _c.execute("""CREATE TABLE IF NOT EXISTS draft_links (
        id TEXT PRIMARY KEY, draft_id TEXT, item_id TEXT, uri TEXT, match TEXT, status TEXT, reason TEXT, created_at TEXT, decided_at TEXT)""")
    if "vocab" not in {r["name"] for r in _c.execute("PRAGMA table_info(draft_links)")}:
        _c.execute("ALTER TABLE draft_links ADD COLUMN vocab TEXT DEFAULT 'schema.org'")

SYSTEM = """You link the terms of a business ontology (made from a relational database) to schema.org.
For each term you get its kind, name, label, description, and a few candidates from that vocabulary. Choose at most
one candidate per term, or none. Choose only when the candidate means the same thing in this business context:
- "exact": the same concept (Product -> Product, supplierName -> the name of an organization).
- "close": clearly related but broader, narrower or slightly different (Supplier -> Organization).
A shared word is not enough: reject candidates from another domain. Most technical columns (keys, flags, load
timestamps) have no counterpart: return nothing for them.
Output raw JSON only: {"links": [{"term": "t3", "uri": "<candidate uri>", "match": "exact|close", "reason": "<one short sentence>"}]}"""

_lock = threading.Lock()
_loaded: tuple[list[dict], object] | None = None  # schema.org terms and their word index


def _parse(data: bytes) -> list[dict]:
    """Classes and properties of schema.org with label, description and the classes a property is used on."""
    import io
    from rdflib import RDF, RDFS, Graph, Namespace
    g, SDO = Graph().parse(io.BytesIO(data), format="turtle"), Namespace("https://schema.org/")
    lit = lambda s, p: str(g.value(s, p) or "")  # noqa: E731
    out = [{"uri": str(s), "kind": "class", "label": lit(s, RDFS.label), "comment": lit(s, RDFS.comment)[:200]}
           for s in g.subjects(RDF.type, RDFS.Class) if str(s).startswith(str(SDO))]
    out += [{"uri": str(s), "kind": "property", "label": lit(s, RDFS.label), "comment": lit(s, RDFS.comment)[:200],
             "domain": ", ".join(sorted(el.local(o) for o in g.objects(s, SDO.domainIncludes))[:4])}
            for s in g.subjects(RDF.type, RDF.Property) if str(s).startswith(str(SDO))]
    return sorted(out, key=lambda t: (t["kind"], t["uri"]))


def _load() -> tuple[list[dict], object]:
    """schema.org, downloaded once into the data directory."""
    global _loaded
    with _lock:
        if _loaded is None:
            VOCAB.mkdir(parents=True, exist_ok=True)
            cache = VOCAB / "schema.org.json"
            if not cache.exists():
                try:
                    with urllib.request.urlopen(SCHEMA_ORG_URL, timeout=60) as r:
                        data = r.read()
                except Exception as e:  # noqa: BLE001
                    raise ValueError(f"schema.org could not be downloaded ({e})") from None
                cache.write_text(json.dumps(_parse(data), ensure_ascii=False))
            targets = json.loads(cache.read_text())
            _loaded = (targets, el.BM25([_text(t) for t in targets]))
        return _loaded


def _text(t: dict) -> str:
    return " ".join(x for x in (el.words(t["label"] or el.local(t["uri"])), el.words(el.local(t["uri"])), t.get("comment", "").lower()) if x)


def short(uri: str) -> str:
    """How a link is shown on a row: schema:Product for schema.org, otherwise host and last segment."""
    m = re.match(r"^https?://schema\.org/(.+)$", uri)
    if m:
        return "schema:" + m.group(1)
    host = re.sub(r"^https?://(www\.)?", "", uri).split("/", 1)[0]
    last = el.local(uri.rstrip("/#")) or uri
    return f"{host} … {last}" if uri.startswith("http") and last != host else uri


def add(item_id: str, uri: str, match: str) -> dict:
    """A link typed by a steward: approved at once. Returns the item's draft id and table. Raises ValueError."""
    uri = (uri or "").strip().strip("<>")
    if not IRI_RE.match(uri):
        raise ValueError("give the full IRI of the term, starting with http://, https:// or urn: (https://schema.org/Product)")
    with D.db() as c:
        it = c.execute("SELECT draft_id, table_name FROM draft_items WHERE id=?", (item_id,)).fetchone()
        if not it:
            raise ValueError("this term is no longer in the draft")
        old = c.execute("SELECT id FROM draft_links WHERE item_id=? AND uri=?", (item_id, uri)).fetchone()
        m = "exact" if match == "exact" else "close"
        if old:  # typed again, or proposed before: it becomes an approved link with the chosen strength
            c.execute("UPDATE draft_links SET status='approved', match=?, decided_at=? WHERE id=?", (m, D.now(), old["id"]))
        else:
            c.execute("INSERT INTO draft_links (id,draft_id,item_id,uri,match,status,reason,created_at,decided_at,vocab) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (str(uuid.uuid4()), it["draft_id"], item_id, uri, m, "approved", "added by a steward", D.now(), D.now(), None))
    return dict(it)


def attach(items: list[dict]) -> list[dict]:
    """Add the links of each item (rejected ones left out) for the review rows."""
    if items:
        with D.db() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM draft_links WHERE draft_id=? AND status != 'rejected' ORDER BY created_at", (items[0]["draft_id"],))]
        by: dict[str, list[dict]] = {}
        for r in rows:
            r["short"] = short(r["uri"])
            by.setdefault(r["item_id"], []).append(r)
        for it in items:
            it["links"] = by.get(it["id"], [])
    return items


def triples(draft_id: str, ns: str) -> str:
    """Approved links as Turtle lines for v1.ttl. Full IRIs, so no prefix has to be declared."""
    with D.db() as c:
        rows = c.execute("""SELECT COALESCE(i.decided_name, i.name) AS name, l.uri, l.match FROM draft_links l JOIN draft_items i ON i.id = l.item_id
                            WHERE l.draft_id=? AND l.status='approved' AND i.status NOT IN ('rejected', 'pruned') ORDER BY 1, 2""", (draft_id,)).fetchall()
    lines = sorted({f"<{ns}{r['name']}> <{SKOS}{'exactMatch' if r['match'] == 'exact' else 'closeMatch'}> <{r['uri']}> ." for r in rows})
    return ("\n# links to other vocabularies, approved by a steward\n" + "\n".join(lines) + "\n") if lines else ""


def propose(draft_id: str, table: str) -> int:
    """Propose schema.org links for the terms of one class. Returns how many were added (they wait for review)."""
    targets, bm25 = _load()
    pools = {"class": [i for i, t in enumerate(targets) if t["kind"] == "class"], "property": [i for i, t in enumerate(targets) if t["kind"] == "property"]}
    items = [it for it in attach(D.list_items(draft_id, None, table)) if it["kind"] in ("class", "subclass", "superclass", "dtprop", "objprop") and it["status"] not in ("rejected", "pruned")
             and not it["links"]]  # a term that already has a link (proposed or approved) is left alone: asking again must not pile up proposals
    terms, cands, lines = {}, {}, []
    for n, it in enumerate(items, 1):
        name = it["decided_name"] or it["name"]
        label = it["decided_label"] if it["decided_label"] is not None else it["label"]
        comment = it["decided_comment"] if it["decided_comment"] is not None else it["comment"]
        pool = pools["class" if it["kind"] in ("class", "subclass", "superclass") else "property"]
        q = " ".join(x for x in (el.words(name), el.words(label or ""), (comment or "").lower()) if x)
        exact = [i for i in pool if el.words(targets[i]["label"] or el.local(targets[i]["uri"])) == el.words(name)]
        idx = list(dict.fromkeys(exact + bm25.top_k(q, pool, K)))[:K]
        tid = f"t{n}"
        terms[tid], cands[tid] = it, {targets[i]["uri"] for i in idx}
        lines.append(json.dumps({"term": tid, "kind": D.KIND_WORDS.get(it["kind"], it["kind"]), "name": name, "label": label, "description": comment,
                                 "candidates": [{"uri": targets[i]["uri"], "about": targets[i]["comment"], **({"used on": targets[i]["domain"]} if targets[i].get("domain") else {})} for i in idx]},
                                ensure_ascii=False))
    if not lines:
        return 0
    with D.db() as c:
        d = c.execute("SELECT provider, domain FROM drafts WHERE id=?", (draft_id,)).fetchone()
    prompt = "\n".join(([f"Business domain: {d['domain']}"] if d["domain"] else []) + [f"Terms of the class stored in table {table.lower()}:", *lines])
    with el.PROVIDER_LOCK:
        el.set_provider(d["provider"])
        resp = el.chat_json(SYSTEM, prompt)
    out = json.loads(resp.choices[0].message.content or "{}", strict=False)
    added = 0
    with D.db() as c:
        for ln in out.get("links") or []:
            it, uri = terms.get(str(ln.get("term"))), str(ln.get("uri", ""))
            if not it or uri not in cands[str(ln.get("term"))] or any(x["uri"] == uri for x in it["links"]):
                continue  # only a candidate that was offered, and not one already on the item
            c.execute("INSERT INTO draft_links (id,draft_id,item_id,uri,match,status,reason,created_at,vocab) VALUES (?,?,?,?,?,?,?,?,?)",
                      (str(uuid.uuid4()), draft_id, it["id"], uri, "exact" if ln.get("match") == "exact" else "close", "review", str(ln.get("reason", ""))[:300], D.now(), "schema.org"))
            added += 1
    return added


@router.post("/ui/drafts/{draft_id}/tables/{table}/links", response_class=HTMLResponse)
def ui_propose(request: Request, draft_id: str, table: str, status: str = Form("all")):
    extra: dict = {}
    try:
        n = propose(draft_id, table)
        extra["link_note"] = f"{n} link{'' if n == 1 else 's'} to schema.org proposed: approve or reject them on their rows." if n else "No term of this class has a counterpart in schema.org."
    except Exception as e:  # noqa: BLE001  (download, LLM or parse failure: say so, change nothing)
        extra["link_error"] = str(e).strip().splitlines()[-1][:300] if str(e).strip() else type(e).__name__
    return templates.TemplateResponse(request, "draft_panel.html", {**D._panel_ctx(draft_id, status, table), **extra})


def _row(request: Request, draft_id: str, table: str, item_id: str, **extra):
    it = next(x for x in D.list_items(draft_id, None, table) if x["id"] == item_id)
    return templates.TemplateResponse(request, "draft_row.html", {"it": it, **extra})


@router.post("/ui/draft-items/{item_id}/links", response_class=HTMLResponse)
def ui_add(request: Request, item_id: str, uri: str = Form(""), match: str = Form("exact")):
    """A link typed on the row; returns the row, with the form kept open and a message if the IRI is not one."""
    try:
        it = add(item_id, uri, match)
    except ValueError as e:
        with D.db() as c:
            r = c.execute("SELECT draft_id, table_name FROM draft_items WHERE id=?", (item_id,)).fetchone()
        if not r:
            raise HTTPException(404) from None
        return _row(request, r["draft_id"], r["table_name"], item_id, link_error=str(e), link_form={"uri": uri, "match": match})
    return _row(request, it["draft_id"], it["table_name"], item_id)


@router.post("/ui/links/{link_id}/{action}", response_class=HTMLResponse)
def ui_decide(request: Request, link_id: str, action: str):
    """Approve, reject or (for an approved link) take back; returns the item's row."""
    if action not in ("approve", "reject"):
        raise HTTPException(400, "approve | reject")
    with D.db() as c:
        r = c.execute("SELECT * FROM draft_links WHERE id=?", (link_id,)).fetchone()
        if not r:
            raise HTTPException(404)
        c.execute("UPDATE draft_links SET status=?, decided_at=? WHERE id=?", ("approved" if action == "approve" else "rejected", D.now(), link_id))
        table = c.execute("SELECT table_name FROM draft_items WHERE id=?", (r["item_id"],)).fetchone()["table_name"]
    return _row(request, r["draft_id"], table, r["item_id"])
