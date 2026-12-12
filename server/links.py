"""Entity linking: say that a draft term means the same as a term defined elsewhere, by its IRI (a schema.org term, an
industry ontology, a company glossary). A steward types the IRI on the term's row. Links are written to v1.ttl as
skos:exactMatch / skos:closeMatch, which name the correspondence without changing what a SPARQL query returns.
Optional: a draft works the same without any link.
"""
from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from server import drafts as D

router = APIRouter()
templates = D.templates
el = D.el

SKOS = "http://www.w3.org/2004/02/skos/core#"
IRI_RE = re.compile(r"^(https?://|urn:)[^\s<>\"{}|\\^`]+$")

with D.db() as _c:
    _c.execute("""CREATE TABLE IF NOT EXISTS draft_links (
        id TEXT PRIMARY KEY, draft_id TEXT, item_id TEXT, uri TEXT, match TEXT, status TEXT, reason TEXT, created_at TEXT, decided_at TEXT)""")
    if "vocab" not in {r["name"] for r in _c.execute("PRAGMA table_info(draft_links)")}:
        _c.execute("ALTER TABLE draft_links ADD COLUMN vocab TEXT DEFAULT 'schema.org'")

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
    from server import auth
    auth.record("link.add", it["draft_id"], f"{it['table_name']} {item_id}", uri=uri.strip(), match=match)
    return _row(request, it["draft_id"], it["table_name"], item_id)


@router.post("/ui/links/{link_id}/{action}", response_class=HTMLResponse)
def ui_decide(request: Request, link_id: str, action: str):
    """Approve or reject a proposed link, or remove an approved one; returns the item's row."""
    if action not in ("approve", "reject"):
        raise HTTPException(400, "approve | reject")
    with D.db() as c:
        r = c.execute("SELECT * FROM draft_links WHERE id=?", (link_id,)).fetchone()
        if not r:
            raise HTTPException(404)
        c.execute("UPDATE draft_links SET status=?, decided_at=? WHERE id=?", ("approved" if action == "approve" else "rejected", D.now(), link_id))
        table = c.execute("SELECT table_name FROM draft_items WHERE id=?", (r["item_id"],)).fetchone()["table_name"]
    from server import auth
    auth.record("link." + action, r["draft_id"], f"{table} {r['item_id']}", uri=r["uri"], before=r["status"])
    return _row(request, r["draft_id"], table, r["item_id"])
