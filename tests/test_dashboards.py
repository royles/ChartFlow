"""Dashboards: charts from separate answers laid out together, over REST and MCP."""

import asyncio
import json
import os
import tempfile
import unittest

import httpx

os.environ.setdefault("CHARTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="chartflow-test-"))

from backend import dashboards
from tests.helpers import shared_app_server

TOTAL = "SELECT SUM(revenue) AS revenue FROM orders"
ORDERS = "SELECT COUNT(*) AS orders FROM orders"
MONTHLY = "SELECT date_trunc('month', order_date) AS month, SUM(revenue) AS revenue FROM orders GROUP BY 1 ORDER BY 1"
CHANNELS = "SELECT channel, SUM(revenue) AS revenue FROM orders GROUP BY 1"


class FillTests(unittest.TestCase):
    def fill(self, widths):
        row = [[None, width, "medium"] for width in widths]
        dashboards._fill(row)
        return [item[1] for item in row]

    def test_rows_span_the_grid(self):
        self.assertEqual(self.fill([3, 3, 3]), [4, 4, 4])
        self.assertEqual(self.fill([3, 3, 3, 3]), [3, 3, 3, 3])
        self.assertEqual(self.fill([8]), [12])
        self.assertEqual(self.fill([6]), [12])
        self.assertEqual(self.fill([6, 4]), [6, 6])
        self.assertEqual(self.fill([4, 4]), [6, 6])

    def test_sizes_follow_the_chart_type(self):
        self.assertEqual(dashboards.fit({"type": "kpi", "spec": {}})[:2], (3, "small"))
        self.assertEqual(dashboards.fit({"type": "line", "spec": {}})[:2], (8, "medium"))
        self.assertEqual(dashboards.fit({"type": "line", "spec": {}, "forecast": {"periods": 6}})[0], 12)
        self.assertEqual(dashboards.fit({"type": "table"})[:2], (12, "medium"))


class DashboardApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.http = httpx.Client(base_url=cls.app.url, timeout=60)
        cls.source = cls.http.get("/api/data-sources").json()["data_sources"][0]["id"]

    @classmethod
    def tearDownClass(cls):
        cls.http.close()

    def chart(self, sql, question):
        reply = self.http.post(f"/api/data-sources/{self.source}/chart", json={"sql": sql, "question": question})
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()["interaction_id"]

    def board(self, title="Sales"):
        reply = self.http.post("/api/dashboards", json={"title": title})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()["id"]

    def add(self, board, interaction_id, **extra):
        reply = self.http.post(f"/api/dashboards/{board}/tiles", json={"interaction_id": interaction_id, **extra})
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def test_build_arrange_and_refresh(self):
        board = self.board()
        bars = self.add(board, self.chart(CHANNELS, "Revenue by channel"))
        line = self.add(board, self.chart(MONTHLY, "Revenue by month"))
        total = self.add(board, self.chart(TOTAL, "Total revenue"), title="Revenue")
        orders = self.add(board, self.chart(ORDERS, "Orders"))
        self.assertEqual((total["width"], total["height"], total["title"]), (3, "small", "Revenue"))
        self.assertEqual((line["width"], line["chart"]["type"]), (8, "line"))

        arranged = self.http.post(f"/api/dashboards/{board}/arrange").json()["tiles"]
        self.assertEqual([t["id"] for t in arranged], [total["id"], orders["id"], line["id"], bars["id"]])
        self.assertEqual([(t["width"], t["height"]) for t in arranged], [(6, "small"), (6, "small"), (12, "medium"), (12, "medium")])
        self.assertEqual([t["position"] for t in arranged], [0, 1, 2, 3])
        self.assertTrue(all(t["columns"] for t in arranged), "each tile carries its data for the text alternative")

        order = [bars["id"], total["id"], orders["id"], line["id"]]
        moved = self.http.patch(f"/api/dashboards/{board}", json={"order": order}).json()
        self.assertEqual([t["id"] for t in moved["tiles"]], order)
        self.assertEqual(self.http.patch(f"/api/dashboards/{board}", json={"order": order[:2]}).status_code, 400)

        self.assertEqual(self.http.patch(f"/api/dashboards/{board}/tiles/{bars['id']}", json={"width": 5}).status_code, 400)
        resized = self.http.patch(f"/api/dashboards/{board}/tiles/{bars['id']}", json={"width": "third", "height": "large", "position": 3}).json()
        self.assertEqual((resized["width"], resized["height"], resized["position"]), (4, "large", 3))
        redrawn = self.http.patch(f"/api/dashboards/{board}/tiles/{bars['id']}", json={"hint": {"type": "table"}}).json()
        self.assertEqual(redrawn["chart"]["type"], "table")

        refreshed = self.http.post(f"/api/dashboards/{board}/refresh").json()
        self.assertTrue(refreshed["refreshed_at"])
        self.assertNotEqual({t["interaction_id"] for t in refreshed["tiles"]}, {total["interaction_id"], orders["interaction_id"]})
        self.assertTrue(all(t["error"] is None for t in refreshed["tiles"]))
        self.assertEqual(next(t for t in refreshed["tiles"] if t["id"] == bars["id"])["chart"]["type"], "table")

        self.assertEqual(self.http.delete(f"/api/dashboards/{board}/tiles/{orders['id']}").status_code, 204)
        self.assertEqual(len(self.http.get(f"/api/dashboards/{board}").json()["tiles"]), 3)
        listed = {d["id"]: d for d in self.http.get("/api/dashboards").json()["dashboards"]}
        self.assertEqual(listed[board]["tiles"], 3)
        self.assertEqual(self.http.delete(f"/api/dashboards/{board}").status_code, 204)
        self.assertEqual(self.http.get(f"/api/dashboards/{board}").status_code, 404)

    def test_title_and_description_can_be_edited_any_time(self):
        board = self.board("Draft")
        for _ in range(2):
            edited = self.http.patch(f"/api/dashboards/{board}", json={"title": " Weekly  sales ", "description": "Revenue by month and channel, for the sales team."})
            self.assertEqual((edited.json()["title"], edited.json()["description"]), ("Weekly sales", "Revenue by month and channel, for the sales team."))
        self.assertEqual(self.http.patch(f"/api/dashboards/{board}", json={"title": "  "}).status_code, 400)
        cleared = self.http.patch(f"/api/dashboards/{board}", json={"description": ""}).json()
        self.assertEqual((cleared["title"], cleared["description"]), ("Weekly sales", ""))
        self.http.patch(f"/api/dashboards/{board}", json={"description": "x" * 900})
        listed = {d["id"]: d for d in self.http.get("/api/dashboards").json()["dashboards"]}
        self.assertEqual(len(listed[board]["description"]), 500)

    def test_mcp_edits_the_details(self):
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with Client(streamable_http_client(f"{self.app.url}/mcp")) as client:
                made = json.loads((await client.call_tool("create_dashboard", {"title": "Before"})).content[0].text)
                await client.call_tool("edit_dashboard", {"dashboard": made["dashboard_id"], "title": "After", "description": "For finance."})
                return made["dashboard_id"]

        board = asyncio.run(run())
        got = self.http.get(f"/api/dashboards/{board}").json()
        self.assertEqual((got["title"], got["description"]), ("After", "For finance."))

    def test_removing_a_chart_refills_its_row_and_later_rows_move_up(self):
        board = self.board("Gaps")
        kpis = [self.add(board, self.chart(sql, q)) for sql, q in ((TOTAL, "a"), (ORDERS, "b"), (TOTAL, "c"))]
        self.assertEqual([t["width"] for t in kpis], [3, 3, 3])
        line = self.add(board, self.chart(MONTHLY, "m"))
        self.http.post(f"/api/dashboards/{board}/arrange")
        before = {t["id"]: t["width"] for t in self.http.get(f"/api/dashboards/{board}").json()["tiles"]}
        self.assertEqual(before[kpis[0]["id"]], 4)
        self.assertEqual(self.http.delete(f"/api/dashboards/{board}/tiles/{kpis[1]['id']}").status_code, 204)
        after = {t["id"]: t["width"] for t in self.http.get(f"/api/dashboards/{board}").json()["tiles"]}
        self.assertEqual([after[kpis[0]["id"]], after[kpis[2]["id"]]], [6, 6])
        self.assertEqual(after[line["id"]], before[line["id"]])
        self.assertEqual(self.http.delete(f"/api/dashboards/{board}/tiles/{kpis[0]['id']}").status_code, 204)
        self.assertEqual(self.http.get(f"/api/dashboards/{board}").json()["tiles"][0]["width"], 12)

    def test_a_tile_keeps_the_chart_as_drawn_in_the_chat(self):
        board = self.board("Drawn as shown")
        interaction = self.chart(CHANNELS, "Revenue by channel")
        tile = self.add(board, interaction, hint={"type": "donut", "sort_x": "asc"})
        self.assertEqual(tile["chart"]["type"], "donut")
        self.assertEqual(tile["hint"]["sort_x"], "asc")

    def test_answers_on_a_dashboard_survive_the_audit_purge(self):
        from backend import audit, db

        board = self.board("Kept")
        kept = self.chart(TOTAL, "Kept")
        gone = self.chart(ORDERS, "Gone")
        self.add(board, kept)
        db.execute("UPDATE interactions SET created_at = '2000-01-01T00:00:00+00:00' WHERE id IN (?, ?)", (kept, gone))
        audit.purge(30)
        self.assertIsNotNone(db.one("SELECT id FROM interactions WHERE id = ?", (kept,)))
        self.assertIsNone(db.one("SELECT id FROM interactions WHERE id = ?", (gone,)))
        self.assertEqual(len(self.http.get(f"/api/dashboards/{board}").json()["tiles"]), 1)

    def test_mcp_builds_and_shows_a_dashboard(self):
        from mcp import Client
        from mcp.client import advertise
        from mcp.client.streamable_http import streamable_http_client
        from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID

        async def run(apps):
            extensions = [advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})] if apps else []
            async with Client(streamable_http_client(f"{self.app.url}/mcp"), extensions=extensions) as client:
                made = json.loads((await client.call_tool("create_dashboard", {"title": f"MCP board {apps}"})).content[0].text)
                for sql in (MONTHLY, TOTAL):
                    drawn = await client.call_tool("render_chart", {"data_source": self.source, "sql": sql})
                    interaction = json.loads(drawn.content[-1].text)["interaction_id"]
                    await client.call_tool("add_to_dashboard", {"dashboard": made["dashboard_id"], "interaction_id": interaction})
                arranged = json.loads((await client.call_tool("arrange_dashboard", {"dashboard": made["title"]})).content[0].text)
                shown = await client.call_tool("show_dashboard", {"dashboard": made["dashboard_id"]})
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                return arranged, shown, tools

        arranged, shown, tools = asyncio.run(run(True))
        self.assertEqual([c["chart_type"] for c in arranged["charts"]], ["kpi", "line"])
        self.assertEqual(tools["show_dashboard"].meta["ui"]["resourceUri"], "ui://chartflow/chart.html")
        self.assertEqual([item.type for item in shown.content], ["text"])
        tiles = shown.structured_content["dashboard"]["tiles"]
        self.assertEqual([t["width"] for t in tiles], [12, 12])
        self.assertTrue(all(t["chart"]["spec"] for t in tiles))

        _, plain, _ = asyncio.run(run(False))
        self.assertEqual([item.type for item in plain.content], ["image", "image", "text"])
        self.assertIsNone(plain.structured_content)


if __name__ == "__main__":
    unittest.main()
