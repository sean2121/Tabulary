"""Things a steward does on the review screen, without the database behind the draft."""
import pytest
from fastapi.testclient import TestClient

from server import chat, links
from server import drafts as D
from server.app import app


def item(draft_id, name):
    with D.db() as c:
        return c.execute("SELECT id FROM draft_items WHERE draft_id=? AND name=?", (draft_id, name)).fetchone()["id"]


def test_link_needs_a_full_iri(draft):
    with pytest.raises(ValueError):
        links.add(item(draft, "Supplier"), "Organization", "exact")


def test_typed_link_is_approved_and_exported(draft):
    links.add(item(draft, "Supplier"), "<https://schema.org/Organization>", "close")
    assert "<http://www.w3.org/2004/02/skos/core#closeMatch> <https://schema.org/Organization>" in D.export_ttl(draft)


def test_typing_a_proposed_link_approves_it(draft):
    links.add(item(draft, "productName"), "https://schema.org/name", "exact")
    with D.db() as c:
        rows = c.execute("SELECT status FROM draft_links WHERE item_id=?", (item(draft, "productName"),)).fetchall()
    assert [r["status"] for r in rows] == ["approved"]


def test_link_labels():
    assert links.short("https://schema.org/Product") == "schema:Product"
    assert links.short("http://purl.org/goodrelations/v1#BusinessEntity") == "purl.org … BusinessEntity"
    assert links.short("urn:x:y") == "urn:x:y"


def test_tool_output_table():
    t = chat._table("| city | n |\n|---|---|\n| Seattle | 3 |\n| a \\| b | 1 |\n(2 results)")
    assert t == {"columns": ["city", "n"], "rows": [["Seattle", "3"], ["a | b", "1"]], "note": "(2 results)"}
    assert chat._table("no rows") is None


def test_instructions_reach_the_prompt():
    assert D.prompt_hint("retail", None) == "retail"
    assert "labels in Japanese" in D.prompt_hint("retail", "labels in  Japanese")
    assert D.prompt_hint(None, None) is None


def test_pages_render(draft):
    ui = TestClient(app)
    assert ui.get("/").status_code == 200
    page = ui.get(f"/ui/drafts/{draft}", params={"table": "DIMPRODUCTS"})
    assert page.status_code == 200 and "FrozenProduct" in page.text
    assert ui.get(f"/ui/drafts/{draft}/panel", params={"table": "DIMPRODUCTS", "status": "review"}).status_code == 200
    assert ui.get(f"/ui/drafts/{draft}", params={"view": "chat"}).status_code == 200


def test_saved_query_parameters():
    from serve import saved
    q = 'SELECT ?n WHERE { ?s :city $city ; :name ?n . FILTER(?n != $city) }'
    assert saved.params(q) == ["city"]
    assert saved.fill(q, {"city": 'Sea"ttle } #'}).count('"Sea\\"ttle } #"') == 2  # a value stays one string literal
    with pytest.raises(ValueError):
        saved.fill(q, {})


def test_saved_queries_are_listed_for_clients(draft):
    from serve import saved
    with D.db() as c:
        c.execute("INSERT INTO draft_queries (id,draft_id,name,description,sparql,created_at) VALUES ('q1',?,?,?,?,?)",
                  (draft, "products_of_brand", "Products of one brand", "SELECT ?p WHERE { ?p :brand $brand }", D.now()))
    assert "- products_of_brand(brand): Products of one brand" in saved.describe(draft)
