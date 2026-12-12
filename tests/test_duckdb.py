"""DuckDB: read-only access, no reach outside the file, and the mapping written without Ontop's bootstrap."""
import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("duckdb_engine")

from server import drafts as D  # noqa: E402
from serve import db as DB  # noqa: E402
from serve import direct_mapping  # noqa: E402

dmp = D.dmp  # the module as the application loads it


@pytest.fixture()
def conninfo(tmp_path):
    f = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(f))
    con.execute("CREATE TABLE store (store_id VARCHAR PRIMARY KEY, city VARCHAR)")
    con.execute("CREATE TABLE sale (sale_id INTEGER PRIMARY KEY, store_id VARCHAR REFERENCES store (store_id), amount DECIMAL(10,2), note VARCHAR)")
    con.execute("CREATE TABLE log (logged_at TIMESTAMP, msg VARCHAR)")
    con.execute("INSERT INTO store VALUES ('S1', 'Seattle'), ('S2', 'Denver')")
    con.execute("INSERT INTO sale VALUES (1, 'S1', 9.50, '50% off'), (2, 'S2', 3.00, NULL)")
    con.close()
    return f"kind=duckdb dbname={f}"


def test_query_and_percent_sign(conninfo):
    cols, rows = DB.query(conninfo, "SELECT count(*) AS n, 10 % 3 AS m FROM sale WHERE note LIKE '%off%'")
    assert (cols, rows) == (["n", "m"], [["1", "1"]])


def test_nothing_is_written_and_no_other_file_is_read(conninfo, tmp_path):
    (tmp_path / "secret.csv").write_text("a\n1\n")
    for sql in ("CREATE TABLE x (a INTEGER)", f"SELECT * FROM read_csv('{tmp_path / 'secret.csv'}')", "SET enable_external_access = true"):
        with pytest.raises(ValueError):
            DB.query(conninfo, sql)


def test_direct_mapping_reads_like_ontops(tmp_path):
    cat = {"tables": [
        {"name": "store", "pk": ["store_id"], "fks": [], "columns": [{"name": "store_id", "type": "varchar"}, {"name": "city", "type": "varchar"}]},
        {"name": "sale", "pk": ["sale_id"], "columns": [{"name": "sale_id", "type": "integer"}, {"name": "store_id", "type": "varchar"}, {"name": "amount", "type": "decimal(10,2)"}],
         "fks": [{"columns": ["store_id"], "ref_table": "store", "ref_columns": ["store_id"]}]},
        {"name": "log", "pk": [], "fks": [], "columns": [{"name": "at", "type": "timestamp"}, {"name": "msg", "type": "varchar"}]}]}
    direct_mapping.write(cat, tmp_path / "boot.obda")
    dm = dmp.direct_mapping(dmp.parse_obda(tmp_path / "boot.obda", "main"))
    assert set(dm) == {"STORE", "SALE", "LOG"}
    assert dm["SALE"]["cols"]["AMOUNT"]["xsd"] == "xsd:decimal" and dm["LOG"]["cols"]["AT"]["xsd"] == "xsd:dateTime"
    assert [(fk["cols"], fk["ref"]) for fk in dm["SALE"]["fks"]] == [(["STORE_ID"], "STORE")]
    assert dm["STORE"]["subject"].endswith("store/store_id={store_id}") and dm["LOG"]["subject"].startswith("_:")
