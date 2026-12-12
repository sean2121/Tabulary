"""Tests run without a database, Ontop or an LLM: a saved draft of the Fabric IQ sample is loaded into a temporary
data directory. Run with `pytest` from the repository root."""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["BUO_DATA_DIR"] = tempfile.mkdtemp(prefix="buo-test-")  # before the server modules are imported
os.environ["LOAD_DEMO"] = "0"

import pytest  # noqa: E402


def _insert(c, table, row):
    cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
    row = {k: v for k, v in row.items() if k in cols}
    c.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))


@pytest.fixture()
def draft():
    """The fixture draft, loaded fresh for each test; gives its id."""
    from server import app  # noqa: F401  (creates every table)
    from server import drafts as D
    f = json.loads((ROOT / "tests" / "fixture_draft.json").read_text())
    with D.db() as c:
        for t in ("draft_queries", "draft_links", "draft_items", "drafts"):
            c.execute(f"DELETE FROM {t}")
        _insert(c, "drafts", f["draft"])
        for it in f["items"]:
            _insert(c, "draft_items", it)
        for ln in f["links"]:
            _insert(c, "draft_links", ln)
    return f["draft"]["id"]
