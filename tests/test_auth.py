"""Sign-in, client tokens and the audit record."""
import pytest
from fastapi.testclient import TestClient

from server import auth
from server.app import app

TOKEN = "t" * 40
BEARER = {"Authorization": f"Bearer {TOKEN}"}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


@pytest.fixture()
def locked(monkeypatch):
    monkeypatch.setenv("BUO_TOKEN", TOKEN)


def test_open_without_a_token(draft):
    assert TestClient(app).get("/").status_code == 200


def test_nothing_is_served_without_signing_in(draft, locked):
    ui = TestClient(app, follow_redirects=False)
    assert ui.get("/").headers["location"] == "/login"
    assert ui.get(f"/ui/drafts/{draft}/panel", headers={"HX-Request": "true"}).headers["hx-redirect"] == "/login"
    for r in (ui.get(f"/api/drafts/{draft}/v1.ttl"), ui.get("/api/audit.jsonl"), ui.post("/mcp", json=LIST), ui.post("/ui/tokens", data={"name": "x"}),
              ui.post("/mcp", json=LIST, headers={"Authorization": "Bearer wrong"})):
        assert r.status_code == 401
    assert ui.get("/static/pico.min.css").status_code == 200 and ui.get("/login").status_code == 200


def test_sign_in_and_a_forged_cookie(draft, locked, monkeypatch):
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    ui = TestClient(app, follow_redirects=False)
    assert ui.post("/login", data={"name": "Aiko", "token": "wrong"}).status_code == 401
    assert ui.post("/login", data={"name": "Aiko", "token": TOKEN}).status_code == 303
    assert ui.get("/").status_code == 200 and "Aiko" in ui.get("/").text
    other = TestClient(app, follow_redirects=False)
    other.cookies.set(auth.COOKIE, ui.cookies[auth.COOKIE].split(".")[0] + "." + "0" * 64)
    assert other.get("/").status_code == 303
    monkeypatch.setenv("BUO_TOKEN", "another" * 6)  # a new token ends the session
    assert ui.get("/").status_code == 303


def test_client_token_opens_mcp_only_until_revoked(draft, locked):
    ui = TestClient(app, follow_redirects=False)
    assert ui.post("/mcp", json=LIST, headers=BEARER).status_code == 200
    page = ui.post("/ui/tokens", data={"name": "laptop"}, headers=BEARER).text
    tok = page.split('<code class="tok">')[1].split("<")[0]
    mine = {"Authorization": f"Bearer {tok}"}
    assert ui.post("/mcp", json=LIST, headers=mine).status_code == 200
    assert ui.get(f"/api/drafts/{draft}/v1.ttl", headers=mine).status_code == 401 and ui.get("/ui/access", headers=mine).status_code == 303
    with auth.D.db() as c:
        row = dict(c.execute("SELECT * FROM api_tokens WHERE name='laptop'").fetchone())
    assert tok not in str(row) and row["last_used_at"]
    assert ui.post(f"/ui/tokens/{row['id']}/revoke", headers=BEARER).status_code == 200
    assert ui.post("/mcp", json=LIST, headers=mine).status_code == 401


def test_decisions_are_recorded_with_who_and_before_and_after(draft, locked):
    ui = TestClient(app, follow_redirects=False)
    ui.post("/login", data={"name": "Aiko", "token": TOKEN})
    with auth.D.db() as c:
        it = dict(c.execute("SELECT * FROM draft_items WHERE draft_id=? AND kind='dtprop' LIMIT 1", (draft,)).fetchone())
    last = auth.entries(1)[0]["id"]
    assert ui.post(f"/ui/draft-items/{it['id']}/decision", data={"decision": "approve", "name": "renamedHere", "label": "L", "comment": "C"}).status_code == 200
    e = auth.entries(1)[0]
    assert e["id"] > last and (e["actor"], e["action"], e["draft_id"]) == ("Aiko", "item.approve", draft)
    assert e["detail"]["before"]["name"] == it["name"] and e["detail"]["after"] == {"status": "approved", "name": "renamedHere", "label": "L", "comment": "C"}
    assert '"renamedHere"' in ui.get("/api/audit.jsonl").text and "item.approve" in ui.get("/ui/access").text


def test_tool_calls_are_recorded_without_rows(draft, locked):
    ui = TestClient(app)
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "describe_schema", "arguments": {}}}
    assert ui.post(f"/mcp/{draft}", json=call, headers=BEARER).status_code == 200
    e = auth.entries(1)[0]
    assert (e["actor"], e["action"], e["target"], e["detail"]["via"]) == ("shared token", "tool.call", "describe_schema", "mcp")


def test_the_record_cannot_be_changed():
    auth.record("test")
    with pytest.raises(Exception, match="append-only"), auth.D.db() as c:
        c.execute("UPDATE audit SET actor='x'")
    with pytest.raises(Exception, match="append-only"), auth.D.db() as c:
        c.execute("DELETE FROM audit")
