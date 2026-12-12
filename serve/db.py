"""One way to reach every supported SQL database.

Scan, the read-only SQL tool, the metric and relation checks and the connection browser all go through here, so
adding a database means adding one entry to DIALECTS (and its JDBC driver to the Ontop image), not touching them.

A database is addressed by a connection string of key=value pairs without a password:

    host=db.example port=5432 dbname=sales user=reader                 (PostgreSQL: no kind needed)
    kind=mysql host=db.example port=3306 dbname=sales user=reader
    kind=duckdb dbname=/duckdb/sales.duckdb                            (DuckDB: the path of the file, nothing else)

The password travels separately (environment variable DB_PASSWORD or PGPASSWORD of the process, or an argument),
never inside the string, a command line or a log.

"Schema" means what the database calls it: a PostgreSQL schema inside the connected database; in MySQL the
database itself, so the only schema of a MySQL connection is its dbname.
"""
from __future__ import annotations

import os
import shlex
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Connection
from sqlalchemy.pool import NullPool


class Dialect:
    """What differs between databases. Everything else is plain SQL."""

    kind = ""
    label = ""
    driver = ""              # SQLAlchemy driver name
    default_port = 0
    jdbc_driver = ""         # for Ontop
    quote_char = '"'
    system_schemas: tuple[str, ...] = ()
    needs_password = True
    escape_percent = True    # the driver reads % as a placeholder marker even without parameters
    ontop_bootstrap = True   # False: Ontop's bootstrap does not see the tables; serve/direct_mapping.py writes the mapping

    def default_schema(self, kv: dict) -> str:
        return "public"

    def url(self, kv: dict, password: str | None) -> URL:
        return URL.create(self.driver, username=kv.get("user") or None, password=password, host=kv.get("host", "localhost"),
                          port=int(kv.get("port") or self.default_port), database=kv.get("dbname") or None)

    def row_estimates(self, schema_literal: str) -> str | None:
        """SQL giving (name, n): estimated rows per table of a schema. None when the catalog has none."""
        return None

    def q(self, ident: str) -> str:
        return self.quote_char + ident.replace(self.quote_char, self.quote_char * 2) + self.quote_char

    def txt(self, expr: str) -> str:
        """expr as text."""
        raise NotImplementedError

    def jdbc_url(self, kv: dict) -> str:
        raise NotImplementedError

    def session(self, c: Connection, schema: str | None, timeout_s: int | None, readonly: bool) -> None:
        """Statements to run first on a new connection."""

    def connect_args(self, connect_timeout: int) -> dict:
        return {"connect_timeout": connect_timeout}

    def bool_minmax(self, col: str) -> tuple[str, str] | None:
        """min / max expressions for a boolean column, when min() does not accept one."""
        return None

    def schemas(self, kv: dict) -> str:
        """SQL listing (name, tables) of the schemas a user would pick from."""
        raise NotImplementedError


class Postgres(Dialect):
    kind, label, driver, default_port, jdbc_driver = "postgresql", "PostgreSQL", "postgresql+psycopg", 5432, "org.postgresql.Driver"
    system_schemas = ("pg_catalog", "information_schema")

    def txt(self, expr: str) -> str:
        return f"({expr})::text"

    def jdbc_url(self, kv: dict) -> str:
        return f"jdbc:postgresql://{kv.get('host', 'localhost')}:{kv.get('port', self.default_port)}/{kv.get('dbname', kv.get('user', ''))}"

    def session(self, c, schema, timeout_s, readonly):
        if readonly:
            c.exec_driver_sql("SET TRANSACTION READ ONLY")
        if timeout_s:
            c.exec_driver_sql(f"SET LOCAL statement_timeout = '{int(timeout_s) * 1000}ms'")
        if schema:
            c.exec_driver_sql(f"SET LOCAL search_path TO {self.q(schema)}, public")

    def bool_minmax(self, col):
        return f"bool_and({col})", f"bool_or({col})"

    def row_estimates(self, schema_literal):
        return ("SELECT cl.relname AS name, CASE WHEN cl.reltuples < 0 THEN NULL ELSE cl.reltuples::bigint END AS n "
                f"FROM pg_class cl JOIN pg_namespace n ON n.oid = cl.relnamespace WHERE n.nspname = {schema_literal}")

    def schemas(self, kv):
        return ("SELECT table_schema AS name, COUNT(*) AS tables FROM information_schema.tables "
                "WHERE table_schema NOT IN ('pg_catalog','information_schema') AND table_schema NOT LIKE 'pg_toast%' GROUP BY 1 ORDER BY 1")


class MySQL(Dialect):
    kind, label, driver, default_port, jdbc_driver = "mysql", "MySQL / MariaDB", "mysql+pymysql", 3306, "com.mysql.cj.jdbc.Driver"
    quote_char = "`"
    system_schemas = ("mysql", "information_schema", "performance_schema", "sys")

    def txt(self, expr: str) -> str:
        return f"CAST({expr} AS CHAR)"

    def jdbc_url(self, kv: dict) -> str:
        return f"jdbc:mysql://{kv.get('host', 'localhost')}:{kv.get('port', self.default_port)}/{kv.get('dbname', '')}"

    def connect_args(self, connect_timeout):
        # ANSI_QUOTES: "name" is an identifier, as in every other database, so SQL written once (by us, by the LLM
        # from describe_schema, in a metric) runs here too. Backticks keep working. Set while connecting, so the
        # driver sees the mode before it reads the catalog.
        return {"connect_timeout": connect_timeout, "init_command": "SET SESSION sql_mode = CONCAT(@@sql_mode, ',ANSI_QUOTES')"}

    def session(self, c, schema, timeout_s, readonly):
        if timeout_s:
            try:
                c.exec_driver_sql(f"SET SESSION max_execution_time = {int(timeout_s) * 1000}")  # MySQL
            except Exception:  # noqa: BLE001
                c.exec_driver_sql(f"SET SESSION max_statement_time = {int(timeout_s)}")         # MariaDB
        if readonly:
            c.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")

    def default_schema(self, kv):
        return kv.get("dbname", "")

    def row_estimates(self, schema_literal):
        return f"SELECT table_name AS name, table_rows AS n FROM information_schema.tables WHERE table_schema = {schema_literal}"

    def schemas(self, kv):
        lit = "'" + str(kv.get("dbname", "")).replace("'", "''") + "'"
        return f"SELECT table_schema AS name, COUNT(*) AS tables FROM information_schema.tables WHERE table_schema = {lit} GROUP BY table_schema"


class DuckDB(Dialect):
    """A DuckDB file, addressed by its path in dbname; no host, user or password. Always opened read-only, so the
    application and Ontop can read it at the same time, and with access to other files and the network switched off:
    a query can reach the tables of this file and nothing else on the machine."""
    kind, label, driver, default_port, jdbc_driver = "duckdb", "DuckDB (file)", "duckdb", 0, "org.duckdb.DuckDBDriver"
    system_schemas = ("information_schema", "pg_catalog")
    needs_password, escape_percent, ontop_bootstrap = False, False, False

    def txt(self, expr: str) -> str:
        return f"CAST({expr} AS VARCHAR)"

    def default_schema(self, kv):
        return "main"

    def url(self, kv, password):
        return URL.create(self.driver, database=kv.get("dbname") or "")

    def jdbc_url(self, kv: dict) -> str:
        return f"jdbc:duckdb:{kv.get('dbname', '')};access_mode=READ_ONLY"

    def connect_args(self, connect_timeout):
        return {"read_only": True}

    def session(self, c, schema, timeout_s, readonly):
        c.exec_driver_sql("SET enable_external_access = false")
        c.exec_driver_sql("SET lock_configuration = true")

    def row_estimates(self, schema_literal):
        return f"SELECT table_name AS name, estimated_size AS n FROM duckdb_tables() WHERE schema_name = {schema_literal}"

    def schemas(self, kv):
        return ("SELECT table_schema AS name, COUNT(*) AS tables FROM information_schema.tables "
                "WHERE table_schema NOT IN ('information_schema','pg_catalog') AND table_catalog = current_database() GROUP BY 1 ORDER BY 1")


DIALECTS: dict[str, Dialect] = {d.kind: d for d in (Postgres(), MySQL(), DuckDB())}
ALIASES = {"postgres": "postgresql", "pg": "postgresql", "mariadb": "mysql"}


def parse(conninfo: str) -> dict:
    return dict(p.split("=", 1) for p in shlex.split(conninfo or "") if "=" in p)


def dialect(conninfo: str | dict) -> Dialect:
    kv = conninfo if isinstance(conninfo, dict) else parse(conninfo)
    kind = (kv.get("kind") or "postgresql").lower()
    kind = ALIASES.get(kind, kind)
    if kind not in DIALECTS:
        raise ValueError(f"database type {kind} is not supported yet (supported: {', '.join(DIALECTS)})")
    return DIALECTS[kind]


def default_password() -> str | None:
    return os.environ.get("DB_PASSWORD") or os.environ.get("PGPASSWORD")


def password_of(env: dict | None) -> str | None:
    """The password a caller put into a child-process style environment (kept as the hand-over format between modules)."""
    if env is None:
        return default_password()
    return env.get("DB_PASSWORD") or env.get("PGPASSWORD")


@contextmanager
def connect(conninfo: str, password: str | None = None, schema: str | None = None, timeout_s: int | None = None,
            readonly: bool = True, connect_timeout: int = 10) -> Iterator[Connection]:
    """A connection inside one transaction that is rolled back at the end: nothing here ever writes."""
    kv = parse(conninfo)
    d = dialect(kv)
    url = d.url(kv, password if password is not None else default_password())
    engine = create_engine(url, poolclass=NullPool, connect_args=d.connect_args(connect_timeout))
    try:
        with engine.connect() as c:
            d.session(c, schema, timeout_s, readonly)
            try:
                yield c
            finally:
                c.rollback()
    finally:
        engine.dispose()


def cell(v) -> str:
    """Values as text, the way psql prints them (the format the rest of the code and the gold answers expect)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "t" if v else "f"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(v).hex()
    if isinstance(v, datetime):
        s = v.isoformat(sep=" ")
        return s[:-3] if v.tzinfo is not None and s.endswith(":00") and s[-6] in "+-" else s  # +00:00 -> +00, as psql
    if isinstance(v, (date, Decimal)):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    return str(v)


def error_text(e: Exception) -> str:
    """The database's own message without the driver's wrapping."""
    orig = getattr(e, "orig", None) or e
    args = getattr(orig, "args", None) or ()
    msg = str(args[-1]) if args and isinstance(orig.args[-1], str) else str(orig)
    diag = getattr(orig, "diag", None)
    if diag is not None and getattr(diag, "message_primary", None):
        msg = diag.message_primary
    return msg.strip().splitlines()[0] if msg.strip() else type(orig).__name__


def query(conninfo: str, sql: str, password: str | None = None, schema: str | None = None, timeout_s: int | None = None,
          max_rows: int | None = None) -> tuple[list[str], list[list[str]]]:
    """Run one statement read-only and return (column names, rows as text). Raises ValueError with the database's message."""
    try:
        with connect(conninfo, password, schema, timeout_s) as c:
            # the statement as written, no bind parameters: ':' is plain SQL, and '%' is doubled because the drivers
            # (psycopg, PyMySQL) still read it as a placeholder marker, which broke LIKE '%x%'
            res = c.exec_driver_sql(sql.replace("%", "%%") if dialect(conninfo).escape_percent else sql)
            cols = [str(k) for k in res.keys()]
            rows = res.fetchmany(max_rows) if max_rows else res.fetchall()
            return cols, [[cell(v) for v in r] for r in rows]
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ValueError(error_text(e)) from None


def records(conninfo: str, sql: str, password: str | None = None, schema: str | None = None, timeout_s: int | None = None) -> list[dict]:
    cols, rows = query(conninfo, sql, password, schema, timeout_s)
    cols = [c.lower() for c in cols]  # MySQL's information_schema returns upper-case column names
    return [dict(zip(cols, r)) for r in rows]


def jdbc(conninfo: str) -> tuple[str, str, str]:
    """(JDBC URL, user, driver class) for Ontop."""
    kv = parse(conninfo)
    d = dialect(kv)
    return d.jdbc_url(kv), kv.get("user", ""), d.jdbc_driver
