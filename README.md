# Bottom-up Ontology

Tables in, vocabulary out.

Draft a business ontology from a relational database with an LLM, review it in a web UI, and query the
live database with SPARQL through [Ontop](https://ontop-vkg.org/). Runs with `docker compose up`.

![Review screen: a steward explains two role codes and Bottom-up Ontology adds the Policyholder and Agent subclasses](docs/review.png)

## Example

The schema says `agreement_party_role.party_role_code` is a `varchar`. It does not say that `PH` is the
policyholder and `AG` the agent. The steward types that one sentence into the review screen, approves the
two proposed subclasses, and the export contains:

```turtle
:Policyholder a owl:Class ; rdfs:label "Policyholder" ; rdfs:subClassOf :AgreementPartyRole .
```

```
target      <.../agreement_party_role/...> a :Policyholder .
source      SELECT * FROM "agreement_party_role" WHERE "party_role_code" = 'PH'
```

Now `?role a :Policyholder` works in SPARQL, and no client needs to know the code `PH`.

## How it works

```mermaid
flowchart LR
  db[(PostgreSQL)] --> scan[Scan: tables, columns, keys, profiles]
  scan --> boot[Bootstrap: Ontop direct mapping]
  boot --> draft[Draft: LLM names, describes, prunes]
  draft --> review[Review: steward approves, edits, asks]
  review --> export[Export: OWL + Ontop mapping]
  export --> serve[Serve: MCP with SPARQL and read-only SQL]
  serve -. queries .-> db
```

1. **Scan** – reads tables, columns, keys and (optionally) column profiles from PostgreSQL (`scan/extract_pg.py`).
   Where the database declares no foreign key, it looks for one in the data: a column whose every value exists in
   another table's primary key becomes a proposed relation.
2. **Bootstrap** – Ontop turns every table, column and foreign key into a mechanical "direct mapping".
3. **Draft** – an LLM prunes and names the result: business names, labels, descriptions, relations,
   value-dependent subclasses (`dm_proto/dm_proto.py`).
4. **Review** – a web UI (`server/`) where a data steward approves, edits, rejects, or asks the LLM to
   change things ("position: 1 = full professor, 2 = ...", "this column refers to the policy, add the
   relation"): renames, value subclasses, and relations the database has no foreign key for. Decisions
   are stored in SQLite.
5. **Export** – `v1.ttl` (OWL) and `v1.obda` (Ontop mapping); the latter converts to R2RML with
   `ontop mapping to-r2rml`.
6. **Serve** – an MCP server (`serve/`) that gives an LLM client the reviewed vocabulary as context,
   SPARQL through Ontop, and a read-only SQL tool, so it can answer business questions over the database
   (see below).

Structure that comes from the database (tables, columns, foreign-key relations) is exported unless
rejected; unreviewed terms carry `buo:reviewStatus "unreviewed"`. Structure that is not in the database
(value subclasses, superclasses, relations inferred from the data, metrics) is exported only after approval.

`stats_level` sets what the LLM sees: schema only, column statistics, or sample values.

### Metrics

A class says what a word means; a metric fixes how a number is computed. A steward adds one under a class, by
typing it or by asking the LLM ("gross margin % = (net sales - cost) / net sales"):

```
grossMarginPct  "Gross Margin %"  over Sale
(SUM(net_sales_amount) - SUM(cost_amount)) / NULLIF(SUM(net_sales_amount), 0)
```

The expression is one SQL aggregate over the table of the class. It is run against the database before it is
saved, listed with its formula in `describe_schema`, and written to the OWL file as an annotated
`buo:Metric`. The client adds the slicing (per store, per month); the formula stays as approved. A metric
that needs columns of several tables is not supported yet.

## How it compares

As of December 2026, from each project's README:

| | Bottom-up Ontology | [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) | [AWS Context Ontology Accelerator](https://github.com/aws/context-ontology-accelerator) |
|---|---|---|---|
| What you get | OWL file and Ontop mapping (convertible to R2RML) | Term catalog stored in Postgres with pgvector, exchanged as Apache Ossie YAML | Semantic context layer: ontologies, a knowledge graph and metrics |
| How questions are answered | SPARQL, rewritten to SQL by Ontop; read-only SQL as a fallback | The agent writes SQL from retrieved terms; names are checked against the catalog | SPARQL federation over a virtual knowledge graph, and graph traversal |
| Where it runs | One `docker compose up`, on any machine | Docker Compose or Kubernetes | AWS |
| Sources | PostgreSQL | 11 SQL engines | Databases and unstructured documents |
| Extras | None: no user accounts, no access control | Web chat, access control, evaluation harness, 4 model roles | Namespaces, role-based access control |

## Limits

- PostgreSQL only.
- No authentication on the web UI or the MCP endpoint: keep it on a trusted network.
- Early-stage, single-author project.

## Run

```sh
cp .env.example .env          # add an LLM key (DeepSeek or OpenAI) or point to a local Ollama
docker compose up --build
open http://localhost:8000/
```

Two demo databases are registered on first start:

- **Insurance demo** – P&C schema from the data.world CWD benchmark (bundled, `db/init/01_insurance.sql`).
- **University demo** – the Ontop tutorial dataset, downloaded from the Ontop repository on first start
  (`docker/load_demo.sh`; set `LOAD_DEMO=0` to skip).

### Without Docker

```sh
pip install -r requirements.txt
# needs Java 17+, psql, and the Ontop CLI with the PostgreSQL JDBC driver in its jdbc/ folder
ONTOP_HOME=/path/to/ontop-cli uvicorn server.app:app --port 8000
```

| Variable | Default | Meaning |
|---|---|---|
| `ONTOP_HOME` | `/opt/ontop` | directory containing the `ontop` launcher |
| `BUO_DATA_DIR` | `./data` | SQLite state and per-draft work files |
| `BUO_CACHE_DIR` | `el_proto/cache` | LLM response cache |
| `DEMO_DB_HOST` / `DEMO_DB_PORT` | `localhost` / `5433` | where the demo Postgres is reachable |
| `DEMO_DB_PASSWORD` | `tabulary` | password of the demo Postgres |
| `BUO_PW_*` (any name) | | passwords of your own databases; a saved connection stores the variable name, `.env` the value |
| `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `OLLAMA_BASE_URL` | | LLM providers |
| `OPENAI_MODEL`, `DEEPSEEK_MODEL`, `OLLAMA_MODEL` | `gpt-4.1-mini`, `deepseek-chat`, `mistral:latest` | default model; the UI lists the provider's models and lets you pick |

## Serve the result to an LLM (MCP)

`serve/mcp_server.py` is a Model Context Protocol server over stdio (plain JSON-RPC, no SDK). It exposes
one finished draft as four tools:

| tool | what it does |
|---|---|
| `describe_schema` | the reviewed vocabulary. Default: classes and properties with the prefixes to use in SPARQL. `mode=sql`: the SQL table, column and JOIN condition behind each term; unreviewed items are marked |
| `sparql` | SPARQL SELECT/ASK over the vocabulary. An `ontop endpoint` child process translates it to SQL with the reviewed mapping, so only mapped terms are reachable; starts on first use (20-30 s) and restarts when review decisions change |
| `query_sql` | fallback: one read-only `SELECT` for what SPARQL cannot express (window functions, DB-specific functions): statement check, `READ ONLY` transaction, timeout, row cap |
| `distinct_values` | values of one column with counts, for decoding codes |

Drafts do not store database passwords, so the connection is passed separately (a connection saved in
the UI, a libpq string, or `BUO_CONNINFO`). Passwords never go on the command line: a saved connection
names an environment variable, the server reads `.env` at start-up, and psql gets the value as `PGPASSWORD`.
Register it with Claude Code, for example:

```sh
# the running stack (Docker or uvicorn) serves MCP over HTTP: latest finished draft, or /mcp/<draft id>
claude mcp add --transport http tabulary http://localhost:8000/mcp

# or run it as a stdio process without the web app
claude mcp add tabulary -- python3 /path/to/tabulary/serve/mcp_server.py \
  --draft <draft id> --connection <saved connection id>
```

Over HTTP the database is the saved connection the draft was created from. Neither the web UI nor the MCP
endpoint has authentication; put an authenticating reverse proxy in front before exposing them beyond a trusted
network. Then ask: "Which policyholders have claims, and what is the total claim amount per policyholder?"
The client calls `describe_schema`, writes SPARQL with the terms it returns and runs it through `sparql`; Ontop turns that into SQL. For computations SPARQL lacks, it falls back to `query_sql`.
Without `--draft` the latest finished draft is used.

## Layout

```
server/      FastAPI app: connections, drafts, review UI, "ask the LLM" edits
serve/       MCP server: reviewed vocabulary as context + read-only SQL for LLM clients
scan/        PostgreSQL catalog extraction (information_schema + profiles)
dm_proto/    draft pipeline: direct mapping -> LLM pruning/naming -> OWL + OBDA
el_proto/    earlier prototype: linking a schema to an existing ontology (shared helpers live here)
bench/       benchmark inputs and scorer (insurance demo vs. the data.world R2RML gold)
db/init/     SQL loaded into the demo Postgres on first start
docker/      container helpers
```

## Benchmark

`python3 dm_proto/dm_proto.py --provider deepseek --stats-level values` scores the insurance draft
against the gold set derived from data.world's R2RML (`el_proto/gold_r2rml.yaml`). The gold treats
every column the R2RML does not touch as "none", so only the lenient scores (identifier columns and
subtype links may be dropped) are meaningful.

### Question answering

`bench/qa/run.py`, with Claude Code (`sonnet`) as the client:

| Database | Raw schema + SQL | Bottom-up Ontology + SQL | Bottom-up Ontology + SPARQL |
|---|---|---|---|
| Insurance demo (clean names, foreign keys) | 10/10 | 10/10 | 10/10 |
| Retail demo (abbreviated names, undocumented codes, logical deletes, no foreign keys) | 8/9 | 9/9 | 9/9 |

One retail question is left out because its gold answer is ambiguous. Small sample, one model.

## License

Apache-2.0 (see LICENSE).

## Third-party material

- Insurance schema and sample data: [datadotworld/cwd-benchmark-data](https://github.com/datadotworld/cwd-benchmark-data), Apache-2.0.
- University dataset: [ontop/ontop-tutorial](https://github.com/ontop/ontop-tutorial), downloaded at runtime, not bundled.
- [Ontop](https://ontop-vkg.org/) (Apache-2.0) is downloaded into the container image.
- `server/static/`: [Pico CSS](https://picocss.com/) 2.0.6 (MIT), [htmx](https://htmx.org/) 2.0.4 (0BSD).
- Optional distractor vocabulary for `el_proto`: download schema.org's Turtle file yourself (CC BY-SA 3.0); it is not bundled.
