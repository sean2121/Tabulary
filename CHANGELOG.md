# Changelog

## 0.1.0 (2026-12-12)

First release.

- Draft an OWL ontology and an Ontop mapping from a PostgreSQL, MySQL / MariaDB or DuckDB database with an LLM
  (OpenAI, DeepSeek or a local model through Ollama).
- Relations without a declared foreign key are proposed from the data.
- Review UI: approve, edit or reject each term; add subclasses, relations and metrics by hand; tell the LLM what the
  schema does not say; look at the rows of a class; link a term to another vocabulary by IRI.
- Ask questions in the UI through the MCP tools, with the SPARQL and the SQL behind each answer.
- Saved queries: a checked query is kept under a name and run as it is.
- MCP server: `describe_schema`, `sparql`, `run_saved_query`, `query_sql`, `distinct_values`.
- Export: OWL (`v1.ttl`) and Ontop mapping (`v1.obda`).
- [Tutorial](docs/tutorial.md) with the data of Microsoft's Fabric IQ ontology tutorial.
