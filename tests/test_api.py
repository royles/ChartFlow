"""End to end: REST, the built-in analyst with a fake LLM, the judge, audit, and MCP over HTTP."""

import asyncio
import base64
import json
import os
import tempfile
import time
import unittest

import httpx

os.environ.setdefault("CHARTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="chartflow-test-"))

from tests import fake_openai
from tests.helpers import Server, shared_app_server

REVENUE_BY_MONTH = "SELECT date_trunc('month', order_date) AS month, SUM(revenue) AS revenue FROM orders GROUP BY 1 ORDER BY 1"
PNG = b"\x89PNG"


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        cls.http = httpx.Client(base_url=cls.app.url, timeout=60)
        cls.source = cls.http.get("/api/data-sources").json()["data_sources"][0]["id"]

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.fake.stop()

    def set_llm(self, on=True, judge="none"):
        body = {
            "openai": {"base_url": self.fake.url + "/v1", "api_key": "sk-test"},
            "llm": {"provider": "openai" if on else "none", "model": "fake"},
            "judge": {"provider": judge, "model": "fake"},
        }
        self.assertEqual(self.http.put("/api/models", json=body).status_code, 200, "models save")

    def url(self, path):
        return f"/api/data-sources/{self.source}{path}"

    def test_sample_source_is_ready(self):
        sources = self.http.get("/api/data-sources").json()["data_sources"]
        self.assertEqual(sources[0]["name"], "Sample retail")
        self.assertEqual(sources[0]["dialect"], "duckdb")
        tables = self.http.get(self.url("/tables")).json()["tables"]
        self.assertEqual({t["table"] for t in tables}, {"orders", "stores", "products", "customers"})

    def test_explore_preview_and_values(self):
        tables = {t["table"]: t for t in self.http.get(self.url("/tables")).json()["tables"]}
        preview = self.http.get(self.url(f"/tables/{tables['orders']['id']}/preview")).json()
        self.assertEqual(len(preview["rows"]), 25)
        values = self.http.get(self.url(f"/tables/{tables['orders']['id']}/columns/channel")).json()
        self.assertEqual({v[0] for v in values["values"]}, {"Store", "Online", "Click and collect"})

    def test_find_data(self):
        found = self.http.post(self.url("/find"), json={"question": "revenue by region"}).json()
        self.assertIn(found["tables"][0]["table"], {"orders", "stores"})

    def test_query_and_chart_choice_follows_data_shape(self):
        out = self.http.post(self.url("/query"), json={"sql": REVENUE_BY_MONTH}).json()
        self.assertEqual(out["chart"]["type"], "line")
        chart = self.http.post(self.url("/chart"), json={"sql": "SELECT SUM(revenue) AS revenue FROM orders", "source": "ui"}).json()
        self.assertEqual(chart["chart"]["type"], "kpi")
        bars = self.http.post(
            self.url("/chart"),
            json={"sql": "SELECT s.region, SUM(o.revenue) AS revenue FROM orders o JOIN stores s USING (store_id) GROUP BY 1"},
        ).json()
        self.assertEqual(bars["chart"]["type"], "bar")
        self.assertTrue(all(c["status"] != "fail" for c in bars["accessibility"]))

    def test_sql_guard_blocks_writes_and_unknown_tables(self):
        for sql in ("DROP TABLE orders", "SELECT 1; SELECT 2", "SELECT * FROM secret_table", "SELECT * FROM information_schema.tables"):
            reply = self.http.post(self.url("/query"), json={"sql": sql})
            self.assertEqual(reply.status_code, 400, sql)

    def test_chart_images_and_csv(self):
        made = self.http.post(self.url("/chart"), json={"sql": REVENUE_BY_MONTH}).json()
        iid = made["interaction_id"]
        png = self.http.get(f"/api/interactions/{iid}/image.png")
        self.assertEqual(png.content[:4], PNG)
        self.assertIn(b"<svg", self.http.get(f"/api/interactions/{iid}/image.svg").content)
        rows = self.http.get(f"/api/interactions/{iid}/data.csv").text.splitlines()
        self.assertEqual(rows[0], "month,revenue")
        again = self.http.get(f"/api/interactions/{iid}/chart", params={"type": "area"}).json()
        self.assertEqual(again["type"], "area")

    def test_docs_offer_an_authorize_button_for_bearer_tokens(self):
        schema = self.http.get("/openapi.json").json()
        scheme = schema["components"]["securitySchemes"]["BearerToken"]
        self.assertEqual((scheme["type"], scheme["scheme"]), ("http", "bearer"))
        self.assertEqual(schema["paths"]["/api/data-sources"]["get"]["security"], [{"BearerToken": []}])
        self.assertNotIn("security", schema["paths"]["/api/health"]["get"])
        self.assertNotIn("security", schema["paths"]["/api/auth/login"]["post"])
        self.assertIn("Authorize", schema["info"]["description"])
        docs = self.http.get("/docs")
        self.assertEqual(docs.status_code, 200)
        self.assertIn("X-CSRF-Token", docs.text)
        self.assertIn("persistAuthorization", docs.text)
        self.assertIn("signed in", schema["info"]["description"].lower())

    def test_builder_writes_dialect_sql(self):
        tables = {t["table"]: t for t in self.http.get(self.url("/tables")).json()["tables"]}
        sql = self.http.post(
            self.url("/builder"),
            json={"table_id": tables["orders"]["id"], "measure": "revenue", "dimension": "order_date", "grain": "month"},
        ).json()["sql"]
        self.assertIn("date_trunc('month'", sql)
        self.assertEqual(self.http.post(self.url("/query"), json={"sql": sql}).status_code, 200)

    def test_builder_refuses_a_measure_of_the_wrong_type(self):
        tables = {t["table"]: t for t in self.http.get(self.url("/tables")).json()["tables"]}
        orders = tables["orders"]
        self.assertTrue(all("kind" in column for column in orders["columns"]))
        text = next(c["name"] for c in orders["columns"] if c["kind"] == "text")
        number = next(c["name"] for c in orders["columns"] if c["kind"] == "numeric")
        for aggregate in ("sum", "avg"):
            reply = self.http.post(self.url("/builder"), json={"table_id": orders["id"], "aggregate": aggregate, "measure": text, "dimension": text})
            self.assertEqual(reply.status_code, 400, aggregate)
            self.assertIn("numeric", reply.json()["detail"])
        counted = self.http.post(self.url("/builder"), json={"table_id": orders["id"], "aggregate": "count_distinct", "measure": text, "dimension": text})
        self.assertEqual(counted.status_code, 200)
        grain = self.http.post(self.url("/builder"), json={"table_id": orders["id"], "aggregate": "sum", "measure": number, "dimension": text, "grain": "month"})
        self.assertEqual(grain.status_code, 400)

    def test_ask_without_an_llm_explores(self):
        self.set_llm(False)
        out = self.http.post(self.url("/ask"), json={"question": "revenue by region", "source": "ui"}).json()
        self.assertEqual(out["mode"], "explore")
        self.assertTrue(out["tables"])

    def test_ask_with_an_llm_draws_and_is_judged(self):
        self.set_llm(True, judge="same")
        out = self.http.post(self.url("/ask"), json={"question": "explore revenue by month", "source": "ui"}).json()
        self.assertEqual(out["mode"], "llm")
        self.assertEqual(out["chart"]["type"], "line")
        self.assertEqual(out["chart"]["title"], "Revenue")
        self.assertEqual([s["type"] for s in out["steps"]], ["sql", "final", "chart", "interpret"])
        self.assertTrue(out["conversation_id"])
        for _ in range(50):
            item = self.http.get(f"/api/interactions/{out['interaction_id']}").json()
            if item["review"]["status"] != "pending":
                break
            time.sleep(0.1)
        self.assertEqual(item["review"]["status"], "done")
        self.assertEqual(item["review"]["llm"]["sql"]["score"], 4)
        chat = self.http.get(f"/api/conversations/{out['conversation_id']}").json()
        self.assertEqual(len(chat["turns"]), 1)

    def wait_for_review(self, interaction_id):
        for _ in range(50):
            item = self.http.get(f"/api/interactions/{interaction_id}").json()
            if item["review"]["status"] != "pending":
                return item
            time.sleep(0.1)
        return item

    def suggest(self, kind):
        fake_openai.judge_reply = {**fake_openai.JUDGE, "chart": {**fake_openai.JUDGE["chart"], "appropriate_type": False, "suggested_type": kind}}

    def test_the_chart_changes_when_the_judge_suggests_a_better_one(self):
        self.set_llm(True, judge="same")
        self.suggest("area")
        try:
            out = self.http.post(self.url("/ask"), json={"question": "explore revenue by month", "source": "ui"}).json()
            self.assertEqual(out["chart"]["type"], "line")
            item = self.wait_for_review(out["interaction_id"])
        finally:
            fake_openai.judge_reply = {}
        self.assertEqual(item["review"]["chart_changed"], {"from": "line", "to": "area"})
        self.assertEqual(item["chart"]["type"], "area")
        self.assertEqual(item["chart_type"], "area")
        self.assertTrue(any("reviewer" in note for note in item["chart"]["notes"]))
        saved = self.http.get(f"/api/conversations/{out['conversation_id']}").json()["turns"][0]
        self.assertEqual(saved["chart"]["type"], "area")

    def test_a_chart_the_person_named_is_kept(self):
        self.set_llm(True, judge="same")
        self.suggest("area")
        try:
            out = self.http.post(self.url("/ask"), json={"question": "explore revenue by month as a line chart", "source": "ui"}).json()
            item = self.wait_for_review(out["interaction_id"])
        finally:
            fake_openai.judge_reply = {}
        self.assertNotIn("chart_changed", item["review"])
        self.assertEqual(item["chart"]["type"], "line")

    def test_a_suggestion_that_does_not_fit_is_ignored(self):
        self.set_llm(True, judge="same")
        self.suggest("heatmap")
        try:
            out = self.http.post(self.url("/ask"), json={"question": "explore revenue by month", "source": "ui"}).json()
            item = self.wait_for_review(out["interaction_id"])
        finally:
            fake_openai.judge_reply = {}
        self.assertNotIn("chart_changed", item["review"])
        self.assertEqual(item["chart"]["type"], "line")

    def test_ask_retries_after_a_failed_query(self):
        self.set_llm(True)
        out = self.http.post(self.url("/ask"), json={"question": "broken revenue by month"}).json()
        self.assertEqual(out["mode"], "llm")
        self.assertEqual(out["steps"][0]["type"], "final")
        self.assertIn("error", out["steps"][0])

    def test_ask_cannot_escape_the_guard(self):
        self.set_llm(True)
        reply = self.http.post(self.url("/ask"), json={"question": "unsafe"})
        self.assertEqual(reply.status_code, 400)
        errors = self.http.get("/api/audit").json()["items"]
        self.assertEqual(errors[0]["mode"], "error")

    def test_feedback_and_audit_export(self):
        made = self.http.post(self.url("/chart"), json={"sql": REVENUE_BY_MONTH}).json()
        iid = made["interaction_id"]
        bad = self.http.post(f"/api/interactions/{iid}/feedback", json={"rating": "down", "reason": "nonsense"})
        self.assertEqual(bad.status_code, 400)
        ok = self.http.post(f"/api/interactions/{iid}/feedback", json={"rating": "down", "reason": "wrong_chart", "comment": "=cmd"})
        self.assertEqual(ok.json()["rating"], "down")
        csv_text = self.http.get("/api/audit/export", params={"format": "csv"}).text
        self.assertIn("wrong_chart", csv_text)
        self.assertIn("'=cmd", csv_text)

    def test_models_never_return_secrets(self):
        self.set_llm(True)
        text = self.http.get("/api/models").text
        self.assertNotIn("sk-test", text)
        test = self.http.post("/api/models/test", json={"role": "llm"}).json()
        self.assertTrue(test["ok"])

    def test_agent_tester_matches_mcp_tool_shapes(self):
        reply = self.http.post("/api/agent/call", json={"tool": "render_chart", "arguments": {"data_source": self.source, "sql": REVENUE_BY_MONTH}})
        body = reply.json()
        self.assertEqual(body["content"][0]["type"], "image")
        self.assertEqual(base64.b64decode(body["content"][0]["data"])[:4], PNG)
        self.assertEqual(body["data"]["chart"]["type"], "line")
        missing = self.http.post("/api/agent/call", json={"tool": "render_chart", "arguments": {"data_source": self.source}})
        self.assertEqual(missing.status_code, 400)

    def test_mcp_tools_over_http(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with streamable_http_client(f"{self.app.url}/mcp") as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = {tool.name for tool in (await session.list_tools()).tools}
                    listed = await session.call_tool("list_data_sources", {})
                    described = await session.call_tool("describe_data_source", {"data_source": self.source})
                    drawn = await session.call_tool("render_chart", {"data_source": self.source, "sql": REVENUE_BY_MONTH})
                    refused = await session.call_tool("run_query", {"data_source": self.source, "sql": "DELETE FROM orders"})
                    return names, listed, described, drawn, refused

        names, listed, described, drawn, refused = asyncio.run(run())
        self.assertTrue({"render_chart", "describe_data_source", "run_query", "ask_for_chart", "rate_chart"} <= names)
        self.assertEqual(json.loads(listed.content[0].text)["data_sources"][0]["name"], "Sample retail")
        self.assertIn("orders", described.content[0].text)
        kinds = [item.type for item in drawn.content]
        self.assertEqual(kinds, ["image", "text"])
        self.assertEqual(json.loads(drawn.content[1].text)["chart"]["type"], "line")
        self.assertTrue(refused.is_error)

    def test_mcp_apps_hosts_get_an_interactive_chart_and_no_png(self):
        from mcp import Client
        from mcp.client import advertise
        from mcp.client.streamable_http import streamable_http_client
        from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID

        async def run():
            ui = advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})
            async with Client(streamable_http_client(f"{self.app.url}/mcp"), extensions=[ui]) as client:
                listed = {tool.name: tool for tool in (await client.list_tools()).tools}
                drawn = await client.call_tool("render_chart", {"data_source": self.source, "sql": REVENUE_BY_MONTH})
                page = await client.read_resource(listed["render_chart"].meta["ui"]["resourceUri"])
                return listed, drawn, page

        listed, drawn, page = asyncio.run(run())
        self.assertEqual(listed["render_chart"].meta["ui"]["resourceUri"], "ui://chartflow/chart.html")
        self.assertEqual(listed["ask_for_chart"].meta["ui"]["resourceUri"], "ui://chartflow/chart.html")
        self.assertEqual([item.type for item in drawn.content], ["text"])
        summary = json.loads(drawn.content[0].text)["chart"]
        self.assertNotIn("vega_lite_spec", summary)
        self.assertIn("interactive", summary["display"])
        chart = drawn.structured_content["chart"]
        self.assertEqual(chart["type"], "line")
        self.assertGreaterEqual(len(chart["spec"]["data"]["values"]), 12)
        html = page.contents[0]
        self.assertEqual(html.mime_type, APP_MIME_TYPE)
        self.assertIn("default-src 'none'", html.text)
        self.assertIn("ui/initialize", html.text)
        self.assertNotRegex(html.text, r"<script[^>]+src=")


if __name__ == "__main__":
    unittest.main()
