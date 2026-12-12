"""Saved queries on the "Ask via MCP" screen: keep a SPARQL query that gave the right answer, so that the next client
runs it instead of writing a new one. The store and the tool are in serve/saved.py and serve/mcp_server.py.
"""
from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from serve import context, saved
from server import drafts as D

router = APIRouter()
templates = D.templates


def _try(draft_id: str, sparql: str) -> str | None:
    """Run the query once (every parameter set to a dummy value); the error text, or None when it runs."""
    from serve import mcp_http  # imports server.drafts
    try:
        srv = mcp_http.server_for(draft_id)
        query = saved.fill(sparql, {p: "x" for p in saved.params(sparql)})
        # SPARQL does not fail on a term that does not exist, it finds nothing: so the terms are checked by name
        known = {c["name"] for c in srv.model["classes"].values()} | {p["name"] for p in srv.model["dtprops"]} | {p["name"] for p in srv.model["objprops"]}
        bare = re.sub(r'"(?:[^"\\]|\\.)*"|PREFIX\s+[^\s<]*\s*<[^>]*>|<[^>\s]*>', " ", query, flags=re.I)
        unknown = sorted({t for t in re.findall(r"(?<![\w:]):([A-Za-z_][\w-]*)", bare) if t not in known})
        if unknown:
            return "not in the approved vocabulary: " + ", ".join(":" + t for t in unknown)
        res = srv.handle({"method": "tools/call", "id": 1, "params": {"name": "sparql", "arguments": {"query": query, "limit": 1}}})["result"]
    except Exception as e:  # noqa: BLE001
        return str(e)[:500]
    return res["content"][0]["text"][:500] if res.get("isError") else None


def add(draft_id: str, name: str, description: str, sparql: str) -> None:
    name, description, sparql = (name or "").strip(), " ".join((description or "").split()), (sparql or "").strip()
    if not saved.NAME_RE.match(name):
        raise ValueError("name: lower-case letters, digits and _ (for example positions_below_safety_stock)")
    if not description:
        raise ValueError("say in a sentence which question this query answers: the LLM chooses by that text")
    if not sparql:
        raise ValueError("the query is empty")
    if saved.get(draft_id, name):
        raise ValueError(f"a saved query named {name} already exists")
    err = _try(draft_id, sparql)
    if err:
        raise ValueError("the query does not run: " + err)
    with D.db() as c:
        c.execute("INSERT INTO draft_queries (id,draft_id,name,description,sparql,created_at,checked_stamp,error) VALUES (?,?,?,?,?,?,?,?)",
                  (str(uuid.uuid4()), draft_id, name, description, sparql, D.now(), context.draft_stamp(draft_id), None))


def check(draft_id: str) -> None:
    """Run every saved query again: a renamed or rejected term breaks the queries that use it."""
    stamp = context.draft_stamp(draft_id)
    for q in saved.all_of(draft_id):
        err = _try(draft_id, q["sparql"])
        with D.db() as c:
            c.execute("UPDATE draft_queries SET checked_stamp=?, error=? WHERE id=?", (stamp, err, q["id"]))


def listing(draft_id: str) -> dict:
    qs = saved.all_of(draft_id)
    stamp = context.draft_stamp(draft_id)
    return {"saved": qs, "saved_stale": any(q["checked_stamp"] != stamp for q in qs)}


def _panel(request: Request, draft_id: str, **extra):
    return templates.TemplateResponse(request, "draft_panel.html", {**D._panel_ctx(draft_id, "all", None, "chat"), **extra})


@router.post("/ui/drafts/{draft_id}/queries", response_class=HTMLResponse)
def ui_add(request: Request, draft_id: str, name: str = Form(""), description: str = Form(""), sparql: str = Form(""), chat_id: str = Form("")):
    try:
        add(draft_id, name, description, sparql)
        from server import auth
        auth.record("query.save", draft_id, name.strip(), description=description, sparql=sparql)
    except ValueError as e:  # keep what was typed and say what is wrong
        return _panel(request, draft_id, query_error=str(e), query_form={"name": name, "description": description, "sparql": sparql, "chat_id": chat_id})
    return _panel(request, draft_id, saved_open=True)


@router.post("/ui/drafts/{draft_id}/queries/check", response_class=HTMLResponse)
def ui_check(request: Request, draft_id: str):
    check(draft_id)
    return _panel(request, draft_id, saved_open=True)


@router.post("/ui/queries/{query_id}/delete", response_class=HTMLResponse)
def ui_delete(request: Request, query_id: str):
    with D.db() as c:
        r = c.execute("SELECT draft_id, name, sparql FROM draft_queries WHERE id=?", (query_id,)).fetchone()
        if not r:
            raise HTTPException(404)
        c.execute("DELETE FROM draft_queries WHERE id=?", (query_id,))
    from server import auth
    auth.record("query.delete", r["draft_id"], r["name"], sparql=r["sparql"])
    return _panel(request, r["draft_id"], saved_open=True)
