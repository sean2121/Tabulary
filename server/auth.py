"""Who may use the server, and a record of what they did.

Access control is off until BUO_TOKEN is set in the environment, so a stack on a laptop stays open. With it set:
- the web UI asks for the token once, and for a name. The name is not verified: it is what the audit record shows
  as the person who decided. The browser keeps a signed cookie.
- /mcp and /api take `Authorization: Bearer <token>`: the shared token, or a client token made on the Access page,
  which opens /mcp only and can be revoked on its own.

The audit table is append-only (triggers refuse UPDATE and DELETE). It holds decisions with the state before and
after, and each tool call with its query and row count. It never holds result rows.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from http.cookies import SimpleCookie
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

from server import drafts as D

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))
COOKIE, SESSION_DAYS = "buo_session", 30
OPEN = ("/static/", "/login")  # reachable without signing in
_actor: contextvars.ContextVar[str] = contextvars.ContextVar("buo_actor", default="anonymous")

with D.db() as _c:
    _c.executescript(
        """
        CREATE TABLE IF NOT EXISTS api_tokens (
          id TEXT PRIMARY KEY, name TEXT, token_hash TEXT UNIQUE, created_at TEXT, created_by TEXT, last_used_at TEXT, revoked_at TEXT);
        CREATE TABLE IF NOT EXISTS audit (
          id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, action TEXT, draft_id TEXT, target TEXT, detail TEXT);
        CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'the audit record is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'the audit record is append-only'); END;
        """
    )


def shared() -> str | None:
    """The shared token; None means access control is off."""
    return (os.environ.get("BUO_TOKEN") or "").strip() or None


def actor() -> str:
    return _actor.get()


def thread(target, *args) -> threading.Thread:
    """A daemon thread that still knows who started it."""
    return threading.Thread(target=contextvars.copy_context().run, args=(target, *args), daemon=True)


# ──────────────────────────────── audit ────────────────────────────────


def record(action: str, draft_id: str | None = None, target: str | None = None, **detail) -> None:
    with D.db() as c:
        c.execute("INSERT INTO audit (at,actor,action,draft_id,target,detail) VALUES (?,?,?,?,?,?)",
                  (D.now(), actor(), action, draft_id, target, json.dumps(detail, ensure_ascii=False, default=str) if detail else None))


def item_state(r) -> dict:
    """What a review decision can change on a term."""
    r = dict(r)
    out = {"status": r["status"], "name": r.get("decided_name") or r["name"], "label": r.get("decided_label") or r["label"],
           "comment": r.get("decided_comment") or r["comment"]}
    detail = r["detail"] if isinstance(r.get("detail"), dict) else json.loads(r.get("detail") or "{}")
    if detail.get("expression"):
        out["expression"] = detail["expression"]
    return out


def item_target(r) -> str:
    return f"{r['kind']} {r['table_name']}.{r['key']}"


def entries(limit: int = 200, after: int = 0) -> list[dict]:
    with D.db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM audit WHERE id > ? ORDER BY id DESC LIMIT ?", (after, limit))]
    for r in rows:
        r["detail"] = json.loads(r["detail"]) if r["detail"] else {}
    return rows


# ──────────────────────────────── sessions and tokens ────────────────────────────────


def _sign(payload: str) -> str:
    key = hashlib.sha256(("buo-session:" + (shared() or "")).encode()).digest()  # a new token ends every session
    return hmac.new(key, payload.encode(), "sha256").hexdigest()


def _cookie(name: str) -> str:
    p = base64.urlsafe_b64encode(json.dumps({"n": name, "t": int(time.time())}).encode()).decode()
    return f"{p}.{_sign(p)}"


def _read_cookie(value: str) -> str | None:
    p, _, sig = (value or "").partition(".")
    if not sig or not hmac.compare_digest(sig, _sign(p)):
        return None
    try:
        d = json.loads(base64.urlsafe_b64decode(p))
    except ValueError:
        return None
    return str(d.get("n")) if time.time() - float(d.get("t", 0)) < SESSION_DAYS * 86400 else None


def _bearer(value: str, path: str) -> str | None:
    if hmac.compare_digest(value.encode(), (shared() or "").encode()):
        return "shared token"
    if not path.startswith("/mcp"):
        return None
    with D.db() as c:
        r = c.execute("SELECT id, name FROM api_tokens WHERE token_hash=? AND revoked_at IS NULL", (hashlib.sha256(value.encode()).hexdigest(),)).fetchone()
        if r:
            c.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (D.now(), r["id"]))
    return f"{r['name']} (client token)" if r else None


class Gate:
    """ASGI middleware: lets a request through when it carries the cookie or a token, and names the actor for the audit record."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not shared():
            return await self.app(scope, receive, send)
        path = scope["path"]
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope["headers"]}
        who = None
        auth = headers.get("authorization", "")
        if auth[:7].lower() == "bearer ":
            who = _bearer(auth[7:].strip(), path)
        if not who and headers.get("cookie"):
            ck = SimpleCookie()
            try:
                ck.load(headers["cookie"])
            except Exception:  # noqa: BLE001  (a malformed Cookie header is the same as none)
                ck = SimpleCookie()
            who = _read_cookie(ck[COOKIE].value) if COOKIE in ck else None
        if who or path.startswith(OPEN):
            tok = _actor.set(who or "anonymous")
            try:
                return await self.app(scope, receive, send)
            finally:
                _actor.reset(tok)
        if path.startswith(("/mcp", "/api")) or (scope["method"] != "GET" and "hx-request" not in headers):
            status, extra, body = 401, [(b"www-authenticate", b"Bearer"), (b"content-type", b"application/json")], b'{"detail": "sign in, or send Authorization: Bearer <token>"}'
        elif "hx-request" in headers:
            status, extra, body = 401, [(b"hx-redirect", b"/login")], b""
        else:
            status, extra, body = 303, [(b"location", b"/login")], b""
        await send({"type": "http.response.start", "status": status, "headers": extra + [(b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def whoami() -> dict:
    """For the page header."""
    return {"on": bool(shared()), "actor": actor()}


# ──────────────────────────────── pages ────────────────────────────────


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if not shared():
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"error": None, "name": ""})


@router.post("/login", response_class=HTMLResponse)
def login(request: Request, name: str = Form(""), token: str = Form("")):
    if not shared():
        return RedirectResponse("/", status_code=303)
    name = " ".join(name.split())[:80]
    ok = hmac.compare_digest(token.strip().encode(), shared().encode())
    if not ok or not name:
        if not ok:
            time.sleep(1)  # slows guessing
            record("login.failed", target=name or None)
        return templates.TemplateResponse(request, "login.html", {"error": "Give your name." if ok else "That is not the token.", "name": name}, status_code=401)
    t = _actor.set(name)
    try:
        record("login")
    finally:
        _actor.reset(t)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, _cookie(name), max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=request.url.scheme == "https")
    return resp


@router.post("/logout")
def logout():
    resp = RedirectResponse("/login" if shared() else "/", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


def _access(request: Request, **extra):
    with D.db() as c:
        tokens = [dict(r) for r in c.execute("SELECT * FROM api_tokens WHERE revoked_at IS NULL ORDER BY created_at")]
    return templates.TemplateResponse(request, "access.html", {"who": whoami(), "tokens": tokens, "audit": entries(), **extra})


@router.get("/ui/access", response_class=HTMLResponse)
def access_page(request: Request):
    return _access(request)


@router.post("/ui/tokens", response_class=HTMLResponse)
def token_create(request: Request, name: str = Form("")):
    name = " ".join(name.split())[:80]
    if not name:
        return _access(request, error="Name the client that will use the token, for example: Claude Code on Ken's laptop.")
    token, tid = "buo_" + secrets.token_urlsafe(32), str(uuid.uuid4())
    with D.db() as c:
        c.execute("INSERT INTO api_tokens (id,name,token_hash,created_at,created_by) VALUES (?,?,?,?,?)",
                  (tid, name, hashlib.sha256(token.encode()).hexdigest(), D.now(), actor()))
    record("token.create", target=name)
    return _access(request, new_token=token, new_name=name)


@router.post("/ui/tokens/{token_id}/revoke", response_class=HTMLResponse)
def token_revoke(request: Request, token_id: str):
    with D.db() as c:
        r = c.execute("SELECT name FROM api_tokens WHERE id=? AND revoked_at IS NULL", (token_id,)).fetchone()
        if not r:
            raise HTTPException(404)
        c.execute("UPDATE api_tokens SET revoked_at=? WHERE id=?", (D.now(), token_id))
    record("token.revoke", target=r["name"])
    return _access(request)


@router.get("/api/audit.jsonl")
def audit_jsonl(after: int = 0):
    """The whole record, oldest first, one JSON object per line; `after` = the last id already fetched."""
    def lines():
        with D.db() as c:
            for r in c.execute("SELECT * FROM audit WHERE id > ? ORDER BY id", (after,)):
                d = dict(r)
                d["detail"] = json.loads(d["detail"]) if d["detail"] else {}
                yield json.dumps(d, ensure_ascii=False) + "\n"
    return StreamingResponse(lines(), media_type="application/x-ndjson")
