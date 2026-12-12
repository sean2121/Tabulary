# Tutorial: from a database to questions

This uses the data of Microsoft's [Fabric IQ ontology tutorial](https://learn.microsoft.com/fabric/iq/ontology/tutorial-0-introduction):
a grocery chain with stores, products, inventory, shipments and refrigeration units. Eight tables, no foreign keys.
The data is loaded into the bundled Postgres on first start.

![The steps of this tutorial](tour.gif)

At the end you have an ontology for these tables that you have reviewed yourself, and an LLM that answers
questions about the data with it.

You need Docker and an LLM key (OpenAI or DeepSeek). The screenshots were made with `gpt-4o`; another model
gives other names and descriptions.

## 1. Start

```sh
cp .env.example .env    # put your key in OPENAI_API_KEY or DEEPSEEK_API_KEY
docker compose up --build
```

Open http://localhost:8000/.

## 2. Create a draft

Choose the connection **Fabric IQ sample (ontology tutorial)**. Set:

- **LLM provider** and **Model**
- **Profile**: `values`. The LLM then sees the most frequent values of each column, not only counts. This sends
  sample values to the LLM provider, which is fine for this data; for your own database decide per case.
- **Business domain hint**: `grocery retail`

Press **Create draft from this schema**. It takes a few minutes. The tool reads the tables and keys, then asks
the LLM for a name, a label and a description for every class and property.

![Connection and draft settings](tutorial/01-connection.png)

## 3. Review

Each table became a class, each column a property. The left list shows the classes with the number of rows that
wait for you.

**Auto** rows come straight from the database and are exported unless you reject them. **Review** rows are the
ones to look at: key columns, names the LLM was less sure of, and everything the database does not declare.

Edit a name, label or description in place. Approve with ✓, reject with ✕, or use **Approve all in review**.
The names matter: they are the words the LLM will later use to write queries.

![Review screen](tutorial/02-review.png)

## 4. Approve the relations

The database declares no foreign keys, so every relation is **inferred**: all values of `store_id` exist in
`dimlocations.location_id`. Read the sentence under each one ("An InventoryPosition is held at a Location")
and approve it if it is true. Check the direction and the name; `heldAt` should read naturally from the first
class to the second. A relation that is not approved cannot be used in a query, so questions that span two
classes fail until you do this.

![Inferred relations](tutorial/03-relations.png)

**Relations map** shows the result.

![Relations map](tutorial/06-map.png)

## 5. Add a subclass

`dimlocations` holds stores and distribution centers in one table. Open **Location**, then **+ Add a subclass**:
column `location_type`, value `STORE`, name `Store`. Do the same for `DC` → `DistributionCenter`.

The value is checked against the database before the subclass is saved. A `Store` is still a `Location`: a
query over `Location` finds both kinds.

![Add a subclass](tutorial/04-subclass.png)

## 6. Tell the LLM what the schema does not say

`inventory_status` is 0 or 1 and nothing says what that means. Open **InventoryPosition** and write in the chat
column:

> inventory_status: 1 = on-hand quantity is below safety stock, 0 = it is not. Write that into its description.

The LLM proposes a change and shows the old and the new text. Nothing is changed until you press **Apply**;
**Discard** drops the proposal. The description is what an LLM client reads before it writes a query, so this is
where such knowledge belongs.

![Proposal from the LLM](tutorial/05-ask.png)

## 7. Look at the rows

**Instances** shows the first rows of a class, read from the database. Useful when a name or a code is unclear
and you want to see what the column really holds.

![Instances](tutorial/07-instances.png)

## 8. Ask

Open **Ask via MCP** and ask:

> Which inventory positions are below safety stock? Show store, product, on-hand quantity and safety stock.

The LLM of the draft answers with the same tools an MCP client gets. It reads the vocabulary, writes SPARQL, and
Ontop turns that into SQL on the live database.

The answer comes with the SPARQL the LLM wrote and the SQL that ran. Here it used the `Store` subclass, the two
approved relations and the meaning of `inventoryStatus` from step 6. Check the query, not only the answer: a
word like "low" or "declining" is not defined anywhere, and the LLM picks a reading.

![Question and query](tutorial/08-mcp.png)

More questions to try:

- Which stores had a refrigeration unit above its maximum safe temperature?
- Which shipments to those stores are still in transit?
- What is the on-shelf availability of frozen products per store?

## 9. Use it from your own LLM client

The same tools are served over MCP. The draft id is in the browser's address bar.

```sh
claude mcp add --transport http bottom-up-ontology http://localhost:8000/mcp/<draft id>
```

**↓ OWL** and **↓ Mapping** download the ontology and the Ontop mapping for use elsewhere.

## Your own database

**+ New connection** on the start page. The password is not typed into the UI: put it in `.env` under a name
like `BUO_PW_CRM` and give that name in the connection. PostgreSQL and MySQL / MariaDB are supported.
