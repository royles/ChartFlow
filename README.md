# ChartFlow

Ask for a chart in plain English. ChartFlow finds the right data in your warehouse, writes the SQL, and draws the chart that fits the shape of the result. It has the same layout as its sibling project [DocFlow](https://github.com/royles/RAGFramework): a left sidebar, a central chat, and the admin pages at the bottom left (Quality, Models, Advanced, Agents).

ChartFlow and DocFlow share one architecture: a FastAPI service that serves a React UI, a REST API for automation and an MCP endpoint for agents, deployed as a Cloudera AI application. DocFlow answers questions from documents; ChartFlow answers them with charts from a data warehouse.

One FastAPI service serves the React UI, the REST API and an MCP endpoint. They all call the same functions in `backend/service.py`.

```
question ──► find tables ──► LLM plans SQL (Trino / Impala) ──► SQL guard ──► warehouse
                                                                               │
 chart + explanation ◄── chart chosen from the data shape ◄── rows ◄──────────┘
        │
        └── judge model reviews SQL, chart and wording; accessibility checks always run
```

## What it does

- **Data sources.** Cloudera Data Warehouse (Impala), Trino, or the bundled sample retail DuckDB. Add several. Connections use SQLAlchemy (`impyla`, `trino`, `duckdb-engine`). On Cloudera AI an Impala source can use a project data connection.
- **Explore.** Switch tables on or off, describe them, preview rows, and see the common values and range of any column.
- **Chart builder (no LLM).** Pick a table, a measure and a grouping; the SQL is written in the source's dialect and can be edited.
- **Ask.** With an LLM set, a short agent loop reads the schema, tries exploratory queries, writes the final SQL, and explains the chart. A failed query is fed back so the model can fix it. Without an LLM it points to the likely tables.
- **Chart choice follows the data.** One number is a single value; time with a measure is a line; categories are bars (horizontal when labels are long); two categories are grouped, stacked or a heatmap; two measures are a scatter; one measure is a histogram; text is a table. The chat offers the other types that fit. Long category lists are trimmed with a note.
- **Accessible by default.** Okabe-Ito colours, line dashes and point shapes in addition to colour, direct bar labels, axis titles, zero baselines for bars, a text description and a data table under every chart. PNG and SVG downloads.
- **Judge.** The judge model scores the SQL against the question and the chart for suitability, honesty and readability, and checks that the written answer is supported by the data. It can suggest a better query. Deterministic accessibility checks run on every chart without a model.
- **Quality.** Every answer is audited with its SQL, models, ratings and scores. Export JSONL or CSV.

### SQL dialects

Trino and Impala each have their own rules text for the LLM, and the SQL is parsed with `sqlglot` before it runs (Trino as `trino`, Impala as `hive`, the closest sqlglot dialect). The guard allows one `SELECT` over the tables that are switched on, refuses table functions and everything else, and adds a row limit. This is a second line of defence: **connect with a read-only warehouse account.**

The dialect rules, the Impala and Trino connection settings and the SQL generated for them have been exercised against DuckDB and unit tests only. Check them against your own virtual warehouse before relying on them. Kerberos sign-in is not implemented; use LDAP (workload password), JWT or a Cloudera AI data connection.

## MCP

Endpoint: `/mcp` (Streamable HTTP) on the application URL. An external LLM does the planning, so the tools work with no model set in the app.

| Tool | Purpose |
| --- | --- |
| `list_data_sources` | Connections and their dialect |
| `describe_data_source` | Tables, columns, join keys, dialect rules |
| `find_data` | Tables and columns that match a question |
| `explore_table` | Rows of a table, or the values and range of a column |
| `run_query` | Run one read-only SELECT, with the recommended chart |
| `render_chart` | Run SQL and return the fitted chart as a PNG, a Vega-Lite spec and accessibility checks |
| `ask_for_chart` | The built-in LLM does it all (needs an LLM) |
| `review_chart` | Ask the judge model to review an answer |
| `rate_chart` | Record thumbs up or down |

Try every tool from the **Agents (MCP)** page first. It runs the same functions an MCP client would call. Client config:

```json
{ "mcpServers": { "chartflow": { "url": "https://<your-app-url>/mcp" } } }
```

## Run on Cloudera AI

Create the project from this repository: `.project-metadata.yaml` installs the dependencies into the project runtime (no virtualenv) and starts the application with `start.py`, which binds to `127.0.0.1:$CDSW_APP_PORT`. It also runs from a notebook cell.

To run elsewhere:

```bash
pip install -r requirements.txt
CDSW_APP_PORT=8100 python3 start.py
```

If a warehouse source runs on workers started with `cdsw.workers`, they must call back to `CDSW_MASTER_IP`. The MCP host allow-list already keeps loopback and `CDSW_MASTER_IP`; add other hosts on the Advanced page or with `CHARTFLOW_MCP_ALLOWED_HOSTS`.

Settings that can be set on the Advanced page or as environment variables: `CHARTFLOW_MAX_ROWS`, `CHARTFLOW_QUERY_TIMEOUT`, `CHARTFLOW_AGENT_STEPS`, `CHARTFLOW_AUDIT_RETENTION_DAYS`, `CHARTFLOW_MCP_ALLOWED_HOSTS`. Data lives in `CHARTFLOW_DATA_DIR` (default `data/`); passwords, tokens and model keys are stored there with owner-only permissions and never returned by the API. See `.env.example`.

## Security

The app relies on the Cloudera AI application proxy for sign-in. [docs/SECURITY-OPTIONS.md](docs/SECURITY-OPTIONS.md) compares the options for securing the UX, the REST API and MCP, shared with DocFlow.

## Built with

ChartFlow is built on these open-source projects. Each keeps its own licence.

| Project | Used for | Licence |
| --- | --- | --- |
| [FastAPI](https://github.com/fastapi/fastapi) | REST API and serving the UI | MIT |
| [Uvicorn](https://github.com/encode/uvicorn) | ASGI server | BSD-3-Clause |
| [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy) | Warehouse connections | MIT |
| [sqlglot](https://github.com/tobymao/sqlglot) | Parsing and guarding Trino and Impala SQL | MIT |
| [DuckDB](https://github.com/duckdb/duckdb) and [duckdb_engine](https://github.com/Mause/duckdb_engine) | The bundled sample warehouse | MIT |
| [impyla](https://github.com/cloudera/impyla) | Impala (Cloudera Data Warehouse) driver | Apache-2.0 |
| [Trino Python client](https://github.com/trinodb/trino-python-client) | Trino driver | Apache-2.0 |
| [Vega-Lite](https://github.com/vega/vega-lite), [Vega](https://github.com/vega/vega) and [vega-embed](https://github.com/vega/vega-embed) | Chart grammar and rendering in the browser | BSD-3-Clause |
| [vl-convert](https://github.com/vega/vl-convert) | Server-side PNG and SVG rendering for MCP | BSD-3-Clause |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | The `/mcp` endpoint (Streamable HTTP) | MIT |
| [boto3](https://github.com/boto/boto3) | AWS Bedrock models | Apache-2.0 |
| [OpenAI Python SDK](https://github.com/openai/openai-python) | OpenAI client API servers | Apache-2.0 |
| [HTTPX](https://github.com/encode/httpx) | HTTP client for the MCP transport and tests | BSD-3-Clause |
| [React](https://github.com/facebook/react) | User interface | MIT |
| [Vite](https://github.com/vitejs/vite) | UI build | MIT |

Colours use the [Okabe-Ito](https://jfly.uni-koeln.de/color/) colour-blind-safe palette. The chart selection, SQL agent and judge are ChartFlow's own code. It is designed to run as a [Cloudera AI](https://docs.cloudera.com/machine-learning/cloud/index.html) application.

## Develop

```bash
cd frontend && npm install && npm run build      # the built UI in frontend/dist is committed
python3 -m unittest discover -s tests -t .
```

`npm run dev` needs `CDSW_APP_PORT` and `CHARTFLOW_API_URL`.
