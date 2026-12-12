<p align="center"><img src="docs/logo.gif" width="150" alt="A database table whose columns rise into a graph of classes"></p>

# Bottom-up Ontology

Draft an OWL ontology from a PostgreSQL, MySQL or DuckDB database with an LLM, review it in a web UI, and query the live
database with SPARQL through [Ontop](https://ontop-vkg.org/).

**[Tutorial →](docs/tutorial.md)** From a sample database to questions, step by step, with screenshots.

[![Tour: pick a database, review the draft, ask a question](docs/tour.gif)](docs/tutorial.md)

## Run

```sh
cp .env.example .env          # add an LLM key (OpenAI or DeepSeek) or point to a local Ollama
docker compose up --build
open http://localhost:8000/
```

Demo databases are registered on first start. Settings are described in `.env.example`.
Next: the [tutorial](docs/tutorial.md).

## How it works

1. **Scan** – tables, columns, keys and column profiles. Where no foreign key is declared, a column whose
   values all exist in another table's primary key becomes a proposed relation.
2. **Draft** – the LLM names and describes classes, properties and relations, and proposes subclasses
   selected by a column value (`party_role_code = 'PH'` → `Policyholder`).
3. **Review** – approve, edit or reject each term; add subclasses, relations and metrics by hand; or tell the
   LLM what the schema does not say ("PH is the policyholder, AG the agent"). Look at a class's rows, link a
   term to another vocabulary by IRI, and try questions in the UI through the same tools an MCP client gets.
4. **Export** – `v1.ttl` (OWL) and `v1.obda` (Ontop mapping, convertible to R2RML).
5. **Serve** – an MCP server gives an LLM client the reviewed vocabulary, SPARQL and read-only SQL.

What comes from the database is exported unless rejected. What does not (value subclasses, superclasses,
inferred relations, metrics) is exported only after approval.

A metric is one SQL aggregate over the table of a class, checked against the database before it is saved:

```
grossMarginPct over Sale:  (SUM(net_sales_amount) - SUM(cost_amount)) / NULLIF(SUM(net_sales_amount), 0)
```

## Use it from an LLM client (MCP)

```sh
claude mcp add --transport http bottom-up-ontology http://localhost:8000/mcp
```

Tools: `describe_schema`, `sparql`, `run_saved_query`, `query_sql`, `distinct_values`. The latest finished draft
is served; `/mcp/<draft id>` selects another.

A query that gave the right answer can be saved under a name on the **Ask via MCP** screen. A client then runs
it as it is when the question fits, instead of writing a new one.

## Access control and audit

Open by default, and the ports listen on this machine only. To put it on a network, set `BUO_TOKEN` in `.env`
(`openssl rand -hex 24`) and `APP_BIND=0.0.0.0`:

- the UI asks for the token and your name;
- `/mcp` and `/api` need `Authorization: Bearer <token>`. Make one token per MCP client under **Access and audit**;
  a client token opens `/mcp` only and can be revoked on its own.

The same page shows the audit record: who approved, edited or rejected what (with the state before and after), and
every tool call with its query, the SQL behind it and the row count, never the rows. `/api/audit.jsonl` gives all of it.
There are no roles yet, and the name typed at sign-in is not verified; put it behind your SSO proxy for that.

## Limits

- PostgreSQL, MySQL / MariaDB and DuckDB files only (others need a dialect entry in `serve/db.py` and a JDBC driver).
  A DuckDB file goes into `./duckdb/` and is opened read-only, without access to other files or the network.
- No authentication on the web UI or the MCP endpoint: keep it on a trusted network.
- A metric cannot span several tables.
- Early-stage, single-author project.

## License

Apache-2.0. Third-party material: insurance demo data from
[datadotworld/cwd-benchmark-data](https://github.com/datadotworld/cwd-benchmark-data) (Apache-2.0);
university demo data from [ontop/ontop-tutorial](https://github.com/ontop/ontop-tutorial), downloaded at
runtime; the ontology tutorial data of [microsoft/fabric-samples](https://github.com/microsoft/fabric-samples)
(MIT): downloaded at runtime, except the sales table (`docker/fabric_iq_factsales.csv`, taken from its Power BI
file) and the draft used as test fixture in `tests/`; [Ontop](https://ontop-vkg.org/) (Apache-2.0), downloaded into the image;
[Pico CSS](https://picocss.com/) (MIT) and [htmx](https://htmx.org/) (0BSD) in `server/static/`.
