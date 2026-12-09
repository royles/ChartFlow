# ChartFlow

Ask for a chart in plain English. ChartFlow finds the right data in your warehouse, writes the SQL, and draws the chart that fits the shape of the result. The layout is a left sidebar, a central chat, and the admin pages at the bottom left (Quality, Models, Advanced, Agents).

ChartFlow is a FastAPI service that serves a React UI, a REST API for automation and an MCP endpoint for agents, deployed as a Cloudera AI application. It answers questions with charts from a data warehouse.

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
- **Pick, don't type.** On a data source's connection form, the Trino catalog, the schema and database boxes, and the schemas to read, can be filled from the warehouse: focusing a box asks it (`SHOW CATALOGS`, `SHOW SCHEMAS FROM <catalog>`, `SHOW DATABASES`) with the details already entered, and the box becomes a drop-down (tick boxes for the schemas to read). The list is read again if the host or sign-in changes, and if the warehouse refuses, the name is typed as before.
- **Explore.** Switch tables on or off, describe them, preview rows, and see the common values and range of any column.
- **Inferred schema.** The Tables and data panel shows each table as a card with its columns. From names, types and sample values ChartFlow infers each table's key, the links between columns of different tables (shown on the column and as a button that jumps to the other table), fact or dimension role, and bronze / silver / gold layer (from schema and table names such as `raw`, `staging`, `clean`, `mart`, `dim_`, and column patterns such as `_ingested_at`, history columns or computed measures), with the reasons one click away. Cards can be grouped by layer. Owners can confirm or reject a link and set a layer by hand. The model is saved with the data source (`data_sources.schema_model`), rebuilt on each catalog refresh with those choices kept, and shared with the chat prompts and the MCP `describe_data_source` tool (`relationships`, per-table `layer`, `role`, `links`). REST: `GET /api/data-sources/{id}/schema`, `POST .../schema/infer`, `PATCH .../schema/links`, `PATCH .../schema/tables/{table_id}`.
- **Cloudera JDBC URLs.** Paste a virtual warehouse or Data Hub JDBC URL (`jdbc:hive2://host/db;transportMode=http;httpPath=...;ssl=true`) into the Host box of an Impala data source and the host, port, database, HTTP path and TLS setting are filled in. As in Cloudera's Airflow guidance, the Impala type is used for Hive virtual warehouses too; a Data Hub's HTTP path is the full `httpPath` (for example `my-cluster/cdp-proxy-api/hive`). For JWT sign-in leave the user name and password blank. A connection test that fails with HTTP 404 says which path answers, or that the host is Trino.
- **Sign-in suggestions.** As a connection form is edited, a panel recommends how to configure authorisation: fixed rules at once (workload user name rather than email, blank user and password for JWT, TLS for Trino passwords, the Data Hub HTTP path), and, once typing pauses and an LLM is set, extra suggestions from it that take the last connection test's error into account. Only the non-secret settings go to the LLM, plus whether a password or token is entered; never the values, and the user name is withheld too. Links in its reply are stripped. `POST /api/data-sources/advise`.
- **Chart builder (no LLM).** Pick a table, a measure and a grouping; the measure list only offers columns of a fitting type (Sum and Average need numbers; Smallest and Largest also take dates; a date grain needs a date column); the SQL is written in the source's dialect and can be edited.
- **Ask.** With an LLM set, a short agent loop reads the schema, tries exploratory queries, writes the final SQL, and explains the chart. A failed query is fed back so the model can fix it. Without an LLM it points to the likely tables.
- **Live steps.** While a question runs, the chat shows each step as it happens: the model writing the SQL, each query it runs (with its SQL and row count, or the error it is fixing), the chart chosen, and the explanation being written, with timings. The browser polls `GET /api/questions/{request_id}/progress`, which only the person who asked can read; the same steps stay under **How I got here** on the answer. Model replies are read as models write them: SQL broken over several lines inside the JSON, reasoning before the answer, a trailing comma, or the action named under another key or left out. A reply with nothing usable shows what the model said, and the model is asked again.
- **Readable numbers.** The explanation is given rounded values and asked to write numbers as a person would (194,091.65, not 194091.65000000029; a column named in thousands, such as `revenue_k`, stays in thousands). Any long decimal that still slips into the explanation, title or assumptions is rounded to two decimals with thousands separators.
- **Chart choice follows the data, by best practice.** The first chart is chosen from the data, not by the LLM, unless you name a type. One number is a single value; time with a measure is a line (bars for a few periods; a trend question always gets a line); categories are sorted bars (horizontal when labels are long); two categories are side-by-side bars so they compare on one baseline, stacked only for parts of a whole that can be added, or a heatmap when there are many; a share across up to five categories is a donut; two measures are a scatter; one measure is a histogram; text is a table. Dates and period labels (2024-Q3, Q3 2024, 2024-W05, Jan 2024, March, Monday, FY24) are always drawn and listed in time order, never alphabetically or by value; when there are too many, the latest are kept. The chat offers the other types that fit. Long category lists are trimmed with a note.
- **Sort, error bars and forecasts.** Each chart has options to re-sort each axis (default, largest or smallest first, A to Z, oldest or newest first), add error bars, and forecast a time series. Error bars use a standard deviation or standard error column, or lower and upper columns, when the query returns them; otherwise they show the mean of the observations with a 95% confidence interval, standard error or standard deviation. Forecasts use exponential smoothing (Holt's damped trend, or Holt-Winters when there are two full seasons) on evenly spaced dates. They are drawn as a dashed line after a marked "Forecast" rule, with 80% and 95% prediction bands. Asking to "forecast" or "predict", or for "error bars", turns them on. The same options are on `render_chart` over MCP (`sort_x`, `sort_y`, `error_bars`, `forecast`).
- **Dashboards.** Under any chart, **Add to dashboard** puts it, as drawn (type, sort, error bars, forecast), on a new or existing dashboard. Dashboards follow design practice: a 12-column grid read left to right and top to bottom in the same order as the page source, so keyboards and screen readers meet the charts in the order they are seen; each chart is sized for its type (headline numbers a quarter, trends two thirds, breakdowns half, tables and heatmaps full width) and fills its tile; **Arrange for me** puts headline numbers in a row of their own, then trends, breakdowns and tables, in full rows of equal height. Every tile has a heading, a text description and its data. In **Edit layout**, move charts with buttons (or by dragging), choose width and height, rename or remove them; changes are announced to screen readers. On narrow screens tiles reflow to two columns, then one. **Refresh data** runs every query again; a chart that fails keeps its last result and says why. Answers on a dashboard are kept when the audit log is purged. A note suggests splitting dashboards of more than nine charts. The title and a description (up to 500 characters) can be edited at any time, from the dashboard page or with `edit_dashboard` over MCP; the list shows descriptions and, with more than a few dashboards, searches titles and descriptions.
- **Room for the chart.** The chat uses the full width of the window and narrows when the SQL, Data or Checks panel opens; charts redraw to fit, and grow to most of the window's height. Written answers keep a readable line length.
- **Accessible by default.** Colour-blind-safe Okabe-Ito colours darkened to 3:1 contrast on white (with a lighter set on dark pages, and a test that enforces both), line dashes and point shapes in addition to colour, direct bar labels, axis titles, zero baselines for bars, a text description and a data table under every chart. PNG and SVG downloads.
- **Only real data.** Every query is checked before it runs: it must read catalog tables, with no typed-in rows or values, no column renamed as a different column, and no join between unrelated types (for example an id to an email). The LLM is told the same, and its explanation may only use values from the result.
- **Suggested first questions.** When a data source's catalog is read, ChartFlow scans its tables and columns and suggests a few high-level questions on the empty chat, in everyday words ("Which product category has the highest unit cost?", never table or column names). With an LLM set it writes them from the schema and drops any that mention a technical name; without one it builds basic ones from the column names. Owners can ask for new ones.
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
| `render_chart` | Run SQL and return the fitted chart (interactive, or a PNG for hosts without MCP Apps), its Vega-Lite spec and accessibility checks |
| `ask_for_chart` | The built-in LLM does it all (needs an LLM); the chart is returned like `render_chart`'s |
| `review_chart` | Ask the judge model to review an answer |
| `rate_chart` | Record thumbs up or down |
| `list_dashboards` / `create_dashboard` | Your dashboards; make a new one |
| `edit_dashboard` | Change a dashboard's title or description so it can be found |
| `add_to_dashboard` | Put a chart from `render_chart` or `ask_for_chart` (by `interaction_id`) on a dashboard, sized for its type |
| `arrange_dashboard` | Lay a dashboard out by best practice, or move, resize or rename one chart |
| `remove_from_dashboard` | Take a chart off a dashboard |
| `show_dashboard` | Show a dashboard in its layout (interactive, or PNGs in reading order), optionally refreshing the data first |

**The Scratchpad.** A built-in, temporary data source (id `scratchpad`, listed last and shown in the sidebar) for data you attach, paste or send. Any request that brings data goes to it, whatever data source is selected or named: the data is analysed on its own, the LLM is told nothing about any data source, and the answer names none (`data_origin.kind` is `context`; chart notes read "Data provided in the request (passed in the context or the prompt), not read from any data source."). The data is private to the chat that supplied it: another chat, or another person, cannot read it, even by id. In the web app it stays with the chat until the chat is deleted or it goes unused for the retention period; over MCP and the API (`render_chart` and `ask_for_chart` take `csv`) it is used once and removed. A chat started on a data source keeps its place in that source's history. The Scratchpad has no tables to browse, its name is reserved, and a chart from it cannot be refreshed on a dashboard.

**Interactive charts first, PNG as the fallback.** `render_chart` and `ask_for_chart` are [MCP Apps](https://github.com/modelcontextprotocol/ext-apps) tools bound to `ui://chartflow/chart.html`. A host that says it supports MCP Apps (the `io.modelcontextprotocol/ui` extension) shows the chart interactively, with tooltips, from the full Vega-Lite spec in the result's `structuredContent`; it gets no PNG, and the text for the model leaves the spec out. Other hosts get a PNG to show inline and the spec in the text. The chart page carries Vega inline and its Content-Security-Policy blocks every network request, so a chart never loads from or sends data to another site.

Try every tool from the **Agents (MCP)** page first. It runs the same functions an MCP client would call, as you. Every MCP request carries a user (see [Security](#security)). Clients that support MCP sign-in only need the URL and open a sign-in page the first time:

```json
{ "mcpServers": { "chartflow": { "url": "https://<your-app-url>/mcp" } } }
```

Other clients send a token made on the **Access** page:

```json
{ "mcpServers": { "chartflow": { "url": "https://<your-app-url>/mcp", "headers": { "Authorization": "Bearer cf_pat_..." } } } }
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

### Developing the UI

The built UI in `frontend/dist` is committed. To change it, run the API, then in a second terminal:

```bash
cd frontend
npm install
CDSW_APP_PORT=5173 CHARTFLOW_API_URL=http://127.0.0.1:8100 npm run dev
```

Rebuild the committed UI when you are done: `npm run build`.

## Working with other Flow services

ChartFlow stands alone; nothing here needs another app. To let a registry such as [WeaveFlow](https://github.com/royles/weaveflow) find it and connect it to DocFlow, ChartFlow and AgentFlow:

- `GET /.well-known/flow-service.json` (public, no secrets) describes what ChartFlow offers over MCP, what it needs and the routes that configure it.
- With `CHARTFLOW_HUB_URL`, `CHARTFLOW_HUB_KEY` (the hub's announce key) and `CHARTFLOW_PUBLIC_URL` set, ChartFlow announces itself to the hub at startup. Leave them blank to add it in the hub by hand.
- The hub can share the list of other services with ChartFlow (`PUT /api/peers`, admin only). Anyone signed in can read it with `GET /api/peers`, and agents with the MCP tool `list_peers`. The list holds names, URLs, MCP URLs and capabilities, never tokens, and is empty until a hub shares it.

## Security

ChartFlow signs in every caller itself, so it works the same on Cloudera AI and elsewhere, with no identity provider to run. The code is in `backend/security/`.

| Surface | Who | How they sign in |
| --- | --- | --- |
| Web app | People | User name and password. The browser gets an HttpOnly, SameSite session cookie, and every change carries a CSRF token. |
| REST API `/api` | Automation | `Authorization: Bearer` with a token for `api`. |
| MCP `/mcp` | Agents and agent harnesses | `Authorization: Bearer` with a token for `mcp`: either from MCP sign-in (OAuth 2.1, below) or a token made on the Access page. |

**Roles.** Each user has any of `ux`, `api` and `mcp`, which say where they may connect, and `admin`, which allows Models, Advanced, Quality and user management, and sees every data source. A token works only on the surface it was made for, so an MCP token cannot call the REST API. Session cookies are never accepted by `/mcp`.

**Owners and sharing.** Any user can add a data source. It belongs to them and is private: only they and admins see it. Mark it public (on the form, or under Settings) to let everyone use it for questions, queries and charts; only the owner and admins can still change its connection, tables or sharing, and admins can hand it to another user. The rule is enforced in the SQL of every catalog query, in the API (404 for what you cannot see, 403 for what you cannot change), in MCP, and in the UI. The app's own sign-in (`CDW_PASSWORD`, `CDW_JWT` and Cloudera AI data connections) is used only by admins' data sources. Data sources from before this, including Sample retail, belong to the first admin and are public.

**API docs and tokens.** `/docs` is the interactive API reference. If you are signed in to the web app in the same browser, its requests use your session (the page adds the CSRF token for writes), so no token is needed. External clients send `Authorization: Bearer <api token>`; on `/docs`, press **Authorize** and paste a token (made on the Access page) to try the API as that token. The token scheme is also in `/openapi.json`, so generated clients pick it up.

**MCP sign-in.** ChartFlow is its own OAuth 2.1 authorization server, following the MCP Authorization specification. `/mcp` answers 401 with `WWW-Authenticate` pointing at `/.well-known/oauth-protected-resource/mcp` (RFC 9728). The client registers itself (RFC 7591), the person signs in on ChartFlow's page, and the client receives a one-hour access token for `mcp` (PKCE S256, RFC 8707 resource) and a refresh token that rotates on every use. Tokens are random, stored only as hashes, and can be revoked on the Access page. They are never passed on to a warehouse or model.

**Do-as.** Switch on "Run queries as the signed-in user" for an Impala or Trino data source. ChartFlow still signs in to the warehouse with the data source's account, and each query runs as the user behind the request: the person in the web app, the token's owner on the API, or the user who signed in the agent over MCP. Warehouse permissions (Ranger policies, row filters, column masks) then apply to that user.

- Impala: the user goes in `impala.doas.user` when each session opens. The account must be allowed to delegate (`--authorized_proxy_user_config`).
- Trino: the user goes in `X-Trino-User` while the account authenticates. Trino's impersonation rules must allow it.

The name sent is ChartFlow's own user name for that person (or the user in the trusted proxy header), not a credential from upstream: Trino receives it as `X-Trino-User` while the request is authenticated as the data source's account, and Impala receives it as `impala.doas.user`. The warehouse must know that exact name and the data source's account must be allowed to act for it (a Trino impersonation rule, Impala delegation). If the names differ, for example an email address in ChartFlow and a short name in the warehouse, choose the form of the name to send on the data source (as signed in, without the @domain, or also lower case). A failed test says which name was sent.

Answers and chats belong to the user who asked, so one user's do-as results are not shown to another. Admins can see every answer on the Quality page, which records who asked.

**First start.** With no users yet, ChartFlow creates an admin named `CHARTFLOW_ADMIN_USER` (default `admin`) with `CHARTFLOW_ADMIN_PASSWORD`, or a generated password printed to the application log once. These variables are read only when there are no users, so set them in the application's environment and restart it. To start again, stop the application, delete `security.db` in the data directory, and start it; the admin is also recreated at the next sign-in if the file is deleted while it runs. The application log says whether the admin was created, or why not (for example a user name with a space). Sign in and change the password, then add users on the Access page. User names are what do-as passes to the warehouse, so use the warehouse user names (for example `chris-royles`). On Cloudera AI, set the application to allow unauthenticated access if external agents must reach it; ChartFlow then does the sign-in itself.

**Single sign-on (optional).** Behind a reverse proxy that signs people in and sets a header such as `Remote-User`, set `CHARTFLOW_TRUSTED_USER_HEADER` to that header name. Only do this when the app can be reached through that proxy alone. `CHARTFLOW_AUTH=off` turns sign-in off for local development.

[docs/SECURITY-OPTIONS.md](docs/SECURITY-OPTIONS.md) has the options that were compared, the choice made, and when to add an external identity provider.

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
| [python-multipart](https://github.com/Kludex/python-multipart) | Form parsing for sign-in and MCP OAuth | Apache-2.0 |
| [HTTPX](https://github.com/encode/httpx) | HTTP client for the MCP transport and tests | BSD-3-Clause |
| [React](https://github.com/facebook/react) | User interface | MIT |
| [Vite](https://github.com/vitejs/vite) | UI build | MIT |

Colours use the [Okabe-Ito](https://jfly.uni-koeln.de/color/) colour-blind-safe palette. The chart selection, SQL agent and judge are ChartFlow's own code. It is designed to run as a [Cloudera AI](https://docs.cloudera.com/machine-learning/cloud/index.html) application.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```
