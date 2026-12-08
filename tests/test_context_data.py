"""Data passed with an MCP request: the reply says so and names no internal data source."""

import json
import unittest

import httpx

from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_uploads import SALES

SOURCE_NAME = "Sample retail"
INTERNAL_TABLES = ("orders", "stores", "products", "customers")


class ContextDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        cls.http = httpx.Client(base_url=cls.app.url, timeout=60)
        body = {
            "openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"},
            "llm": {"provider": "openai", "model": "fake"},
            "judge": {"provider": "none", "model": "fake"},
        }
        assert cls.http.put("/api/models", json=body).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.fake.stop()

    def call(self, tool, **arguments):
        response = self.http.post("/api/agent/call", json={"tool": tool, "arguments": arguments})
        return response

    def test_ask_with_only_csv_names_no_data_source_and_says_where_the_data_came_from(self):
        before = len(fake_openai.calls)
        response = self.call("ask_for_chart", question="chart total sales by quarter by channel", csv=SALES)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["data_origin"]["kind"], "context")
        self.assertIn("context or the prompt", data["data_origin"]["text"])
        self.assertIn(data["data_origin"]["text"], data["chart"]["notes"])
        text = json.dumps(data)
        self.assertNotIn(SOURCE_NAME, text)
        self.assertNotIn("data_source", text.replace("not read from any data source", "").replace("data sources", ""))
        prompts = " ".join(call["prompt"] for call in fake_openai.calls[before:])
        self.assertNotIn(SOURCE_NAME, prompts)
        self.assertTrue(prompts, "the model was asked")
        for table in INTERNAL_TABLES:
            self.assertNotIn(f"TABLE {table}", prompts)
        self.assertIn("never mention a data source", prompts)

    def test_render_chart_over_csv_needs_no_data_source(self):
        sql = "SELECT sales_channel, SUM(total_revenue) AS sales FROM uploaded_data GROUP BY 1 ORDER BY 2 DESC"
        response = self.call("render_chart", sql=sql, csv=SALES)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["data_origin"]["kind"], "context")
        self.assertEqual(data["data_origin"]["tables"], ["uploaded_data"])
        self.assertNotIn(SOURCE_NAME, json.dumps(data))
        self.assertEqual({row[0] for row in data["rows"]}, {"Online", "Offline"})

    def test_context_data_cannot_reach_the_warehouse(self):
        response = self.call("render_chart", sql="SELECT * FROM orders", csv=SALES)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(SOURCE_NAME, response.text)

    def test_without_a_source_or_data_there_is_a_clear_error(self):
        self.assertIn("csv", self.call("render_chart", sql="SELECT 1").text)
        self.assertIn("csv", self.call("ask_for_chart", question="anything").text)

    def test_a_data_source_answer_says_which_source_it_used(self):
        source = self.http.get("/api/data-sources").json()["data_sources"][0]
        data = self.call("render_chart", data_source=source["id"], sql="SELECT channel, SUM(revenue) AS revenue FROM orders GROUP BY 1").json()["data"]
        self.assertEqual(data["data_origin"]["kind"], "data_source")
        self.assertEqual(data["data_origin"]["data_source"], source["name"])
        self.assertNotIn(data["data_origin"]["text"], data["chart"].get("notes") or [])

    def test_a_chart_from_context_cannot_be_refreshed_and_says_why(self):
        sql = "SELECT sales_channel, SUM(total_revenue) AS sales FROM uploaded_data GROUP BY 1"
        made = self.call("render_chart", sql=sql, csv=SALES).json()["data"]
        board = self.call("create_dashboard", title="From context").json()["data"]
        self.call("add_to_dashboard", dashboard="From context", interaction_id=made["interaction_id"])
        shown = self.call("show_dashboard", dashboard="From context", refresh=True).json()["data"]
        errors = [tile.get("error") or "" for tile in shown["charts"]]
        self.assertTrue(any("provided in the request" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
