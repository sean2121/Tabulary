"""Ask the data from the UI the way an MCP client would: the draft's LLM gets the MCP server's instructions and tool
list (serve/mcp_server.py), calls the tools through the same handler an MCP client reaches, and every call and result
is shown. A way to see what the reviewed vocabulary can answer without connecting a client; nothing in the draft changes.
"""
from __future__ import annotations

import json
import re
import traceback
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from server import drafts as D

router = APIRouter()
templates = D.templates
dmp = D.dmp
el = D.el

with D.db() as _c:
    _c.execute("""CREATE TABLE IF NOT EXISTS draft_chats (
        id TEXT PRIMARY KEY, draft_id TEXT, question TEXT, status TEXT, steps TEXT, answer TEXT, error TEXT, created_at TEXT)""")

MAX_CALLS = 8
RESULT_CHARS = 6000  # of a query result kept in the prompt; the vocabulary (describe_schema) is kept whole

SYSTEM = """You are an assistant connected to an MCP server. Server instructions:
{instructions}

Tools:
{tools}

Work in steps. Each reply is raw JSON, one of:
{{"tool": "<tool name>", "arguments": {{...}}}}   to call one tool; you get its result in the next turn
{{"answer": "<text>"}}                            when the results answer the question
Use only terms the vocabulary gives. If a tool returns an error, correct the call and try again. When the question
uses a word the vocabulary does not define (a threshold, "low", "declining"), choose a reasonable reading and say in
the answer which one you chose. The answer is short plain text in the language of the question, with the figures
that matter; the full result tables are shown to the user next to it, so do not repeat them."""


def _table(text: str) -> dict | None:
    """A markdown table as the tools print it -> columns, rows and the line after it ("(3 results)")."""
    lines = text.strip().splitlines()
    if len(lines) < 2 or not lines[0].startswith("|") or not lines[1].startswith("|---"):
        return None
    cells = lambda ln: [c.strip() for c in ln.strip().strip("|").replace("\\|", "\x00").split("|")]  # noqa: E731
    body = [ln for ln in lines[2:] if ln.startswith("|")]
    return {"columns": cells(lines[0]), "rows": [[c.replace("\x00", "|") for c in cells(ln)] for ln in body],
            "note": " ".join(ln for ln in lines[2:] if not ln.startswith("|"))}


def _load(r) -> dict:
    h = dict(r)
    h["steps"] = json.loads(h["steps"] or "[]")
    for s in h["steps"]:
        s["query"] = s.get("ran") or s["arguments"].get("query") or s["arguments"].get("sql")
        s["lang"] = "SPARQL" if s.get("ran") or s["arguments"].get("query") else "SQL"
        s["table"] = None if s["error"] else _table(s["result"])
    return h


def history(draft_id: str) -> list[dict]:
    with D.db() as c:
        return [_load(r) for r in c.execute("SELECT * FROM draft_chats WHERE draft_id=? ORDER BY created_at DESC LIMIT 20", (draft_id,))]


def _sql_behind(srv, query: str) -> str | None:
    """The SQL Ontop sent to the database for a SPARQL query, so the answer can be traced to the tables. None if unavailable."""
    from serve import context, ontop
    from serve import db as DB
    try:
        ttl, obda = srv.exports()
        url = ontop.ensure(srv.draft_id, context.draft_stamp(srv.draft_id), srv.conninfo, DB.password_of(srv.env), ttl, obda)
        plan = ontop.reformulate(url, query)
    except Exception:  # noqa: BLE001
        return None
    at = plan.find("\nSELECT ")  # the plan starts with Ontop's own notation; the SQL follows
    return plan[at + 1:].strip() if at >= 0 else None


def trace(srv, draft_id: str, tool: str, args: dict, res: dict) -> dict:
    """What ran behind a tool call, for the page and for the audit record: the saved query as it ran, and the SQL sent to the database."""
    from serve import saved
    out: dict = {}
    if res.get("isError"):
        return out
    if tool == "sparql":
        out["sql"] = _sql_behind(srv, str(args.get("query", "")))
    if tool == "run_saved_query":  # show the checked query that ran, not only its name
        q = saved.get(draft_id, str(args.get("name") or "").strip())
        out["saved"], out["ran"] = q["name"], saved.fill(q["sparql"], args.get("arguments") if isinstance(args.get("arguments"), dict) else {})
        out["sql"] = _sql_behind(srv, out["ran"])
    return out


def audit_call(draft_id: str, via: str, tool: str, args: dict, res: dict, extra: dict) -> None:
    """One line per tool call: the query, never the rows it returned."""
    from serve import context
    from server import auth
    text = res["content"][0]["text"]
    n = re.search(r"\((\d+) (?:results|rows)\)\s*$", text)
    auth.record("tool.call", draft_id, tool, via=via, arguments=args, error=text[:300] if res.get("isError") else None,
                rows=int(n.group(1)) if n else None, draft_version=context.draft_stamp(draft_id), **extra)


def _run(chat_id: str) -> None:
    from serve import mcp_http  # imports server.drafts
    with D.db() as c:
        r = dict(c.execute("SELECT * FROM draft_chats WHERE id=?", (chat_id,)).fetchone())
        d = dict(c.execute("SELECT provider FROM drafts WHERE id=?", (r["draft_id"],)).fetchone())
        earlier = [dict(x) for x in c.execute("SELECT question, answer FROM draft_chats WHERE draft_id=? AND status='done' AND created_at < ? ORDER BY created_at DESC LIMIT 4",
                                              (r["draft_id"], r["created_at"]))][::-1]
    try:
        srv = mcp_http.server_for(r["draft_id"])
        system = SYSTEM.format(instructions=srv.handle({"method": "initialize", "id": 0})["result"]["instructions"],
                               tools=json.dumps(srv.tools(), ensure_ascii=False, indent=1))
        steps: list[dict] = []
        answer = None
        for _ in range(MAX_CALLS + 1):
            parts = []
            if earlier:  # so "those stores" in a follow-up means something
                parts += ["Earlier in this conversation:"] + [f"Q: {e['question']}\nA: {e['answer']}" for e in earlier] + [""]
            parts += ["Question:", r["question"], ""]
            for n, s in enumerate(steps, 1):
                res = s["result"] if s["tool"] == "describe_schema" or len(s["result"]) <= RESULT_CHARS else s["result"][:RESULT_CHARS] + "\n(cut)"
                parts += [f"Call {n}: {s['tool']} {json.dumps(s['arguments'], ensure_ascii=False)}", "Result:", res, ""]
            parts.append("No calls left: give the answer now." if len(steps) >= MAX_CALLS else "Your next step:")
            with el.PROVIDER_LOCK:
                el.set_provider(d["provider"])
                resp = el.chat_json(system, "\n".join(parts))
            # strict=False: a query written with real line breaks inside the JSON string is still read
            out = json.loads(resp.choices[0].message.content or "{}", strict=False)
            if out.get("answer") or not out.get("tool") or len(steps) >= MAX_CALLS:
                answer = str(out.get("answer") or "No answer.")
                break
            args = out.get("arguments") if isinstance(out.get("arguments"), dict) else {}
            res = srv.handle({"method": "tools/call", "id": len(steps) + 1, "params": {"name": str(out["tool"]), "arguments": args}})["result"]
            steps.append({"tool": str(out["tool"]), "arguments": args, "result": res["content"][0]["text"], "error": bool(res.get("isError"))})
            extra = trace(srv, r["draft_id"], str(out["tool"]), args, res)
            steps[-1].update(extra)
            audit_call(r["draft_id"], "chat", str(out["tool"]), args, res, extra)
            with D.db() as c:
                c.execute("UPDATE draft_chats SET steps=? WHERE id=?", (json.dumps(steps, ensure_ascii=False), chat_id))
        with D.db() as c:
            c.execute("UPDATE draft_chats SET status='done', answer=? WHERE id=?", (answer, chat_id))
    except Exception:  # noqa: BLE001
        with D.db() as c:
            c.execute("UPDATE draft_chats SET status='failed', error=? WHERE id=?", (traceback.format_exc()[-2000:], chat_id))


@router.post("/ui/drafts/{draft_id}/chat", response_class=HTMLResponse)
def ui_ask(request: Request, draft_id: str, question: str = Form("")):
    if question.strip():
        cid = str(uuid.uuid4())
        with D.db() as c:
            c.execute("INSERT INTO draft_chats (id,draft_id,question,status,steps,created_at) VALUES (?,?,?,?,?,?)", (cid, draft_id, question.strip(), "running", "[]", D.now()))
        from server import auth
        auth.record("chat.ask", draft_id, question=question.strip())
        auth.thread(_run, cid).start()
    return templates.TemplateResponse(request, "draft_panel.html", D._panel_ctx(draft_id, "all", None, "chat"))


@router.post("/ui/drafts/{draft_id}/chat/clear", response_class=HTMLResponse)
def ui_clear(request: Request, draft_id: str):
    with D.db() as c:
        c.execute("DELETE FROM draft_chats WHERE draft_id=? AND status != 'running'", (draft_id,))
    return templates.TemplateResponse(request, "draft_panel.html", D._panel_ctx(draft_id, "all", None, "chat"))


@router.get("/ui/chats/{chat_id}", response_class=HTMLResponse)
def ui_chat(request: Request, chat_id: str):
    with D.db() as c:
        r = c.execute("SELECT * FROM draft_chats WHERE id=?", (chat_id,)).fetchone()
    if not r:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "chat_run.html", {"h": _load(r), "d": {"id": r["draft_id"]}})
