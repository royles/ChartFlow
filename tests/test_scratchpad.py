"""The Scratchpad: a temporary place for attached or pasted data, apart from every data source and private to its chat."""

import json
import unittest

import httpx

from backend import uploads
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_uploads import SALES


class ScratchpadTests(unittest.TestCase):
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
        cls.source = next(item["id"] for item in cls.http.get("/api/data-sources").json()["data_sources"] if not item.get("scratchpad"))

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.fake.stop()

    def ask(self, ref, question, expect=200, **extra):
        response = self.http.post(f"/api/data-sources/{ref}/ask", json={"question": question, "source": "ui", **extra})
        self.assertEqual(response.status_code, expect, response.text)
        return response.json()

    def test_it_is_listed_as_a_built_in_data_source(self):
        listed = self.http.get("/api/data-sources").json()["data_sources"]
        pad = next(item for item in listed if item["id"] == "scratchpad")
        self.assertEqual((pad["name"], pad["scratchpad"], pad["included_count"]), ("Scratchpad", True, 0))
        self.assertEqual(self.http.get("/api/data-sources/scratchpad").json()["id"], "scratchpad")

    def test_it_has_no_tables_to_describe_and_its_name_is_reserved(self):
        self.assertEqual(self.http.get("/api/data-sources/scratchpad/tables").status_code, 400)
        made = self.http.post("/api/data-sources", json={"name": "scratchpad", "kind": "sample"})
        self.assertEqual(made.status_code, 400)

    def test_data_attached_to_a_chat_on_a_data_source_goes_to_the_scratchpad(self):
        out = self.ask(self.source, "chart total sales by quarter by channel\n\n" + SALES)
        self.assertNotIn("Sample retail", json.dumps(out))
        self.assertEqual(out["data_origin"]["kind"], "context")
        mine = self.http.get(f"/api/data-sources/{self.source}/conversations").json()["conversations"]
        self.assertIn(out["conversation_id"], [chat["id"] for chat in mine])
        pad = self.http.get("/api/data-sources/scratchpad/conversations").json()["conversations"]
        self.assertNotIn(out["conversation_id"], [chat["id"] for chat in pad])

    def test_a_chat_on_the_scratchpad_keeps_its_data_for_follow_ups(self):
        first = self.ask("scratchpad", "chart total sales by quarter by channel", files=[{"name": "data.csv", "content": SALES}])
        chat = first["conversation_id"]
        self.assertIsNone(first["data_source"])
        again = self.ask("scratchpad", "same again", conversation_id=chat)
        self.assertEqual(sorted(again["rows"]), sorted(first["rows"]))
        pad = self.http.get("/api/data-sources/scratchpad/conversations").json()["conversations"]
        self.assertIn(chat, [item["id"] for item in pad])

    def test_the_scratchpad_needs_data(self):
        self.ask("scratchpad", "chart something", expect=400)

    def test_data_belongs_to_its_chat(self):
        first = self.ask("scratchpad", "chart total sales by quarter by channel", files=[{"name": "data.csv", "content": SALES}])
        upload = first["uploads"][0]["id"]
        other = self.ask("scratchpad", "chart total sales by quarter by channel", files=[{"name": "data.csv", "content": SALES}])
        reply = self.http.post(
            "/api/data-sources/scratchpad/ask",
            json={"question": "again", "source": "ui", "conversation_id": other["conversation_id"], "upload_ids": [upload]},
        )
        self.assertEqual(reply.status_code, 400)
        self.assertIn("no longer available", reply.json()["detail"])
        third = self.http.post("/api/data-sources/scratchpad/ask", json={"question": "again", "source": "ui", "upload_ids": [upload]})
        self.assertEqual(third.status_code, 400)

    def test_another_person_cannot_use_a_chats_data(self):
        first = self.ask("scratchpad", "chart total sales by quarter by channel", files=[{"name": "data.csv", "content": SALES}])
        chat = first["conversation_id"]
        original = uploads.security.current_user
        uploads.security.current_user = lambda: "someone-else"
        try:
            self.assertEqual(uploads.resolve(chat, []), [])
            self.assertEqual(uploads.for_chat(chat), [])
        finally:
            uploads.security.current_user = original
        self.assertEqual(len(uploads.resolve(chat, [])), 1)

    def test_data_sent_over_the_api_is_not_kept(self):
        before = uploads.db.one("SELECT COUNT(*) AS n FROM uploads")["n"]
        response = self.http.post("/api/data-sources/scratchpad/ask", json={"question": "chart total sales by quarter by channel", "files": [{"name": "data.csv", "content": SALES}]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(uploads.db.one("SELECT COUNT(*) AS n FROM uploads")["n"], before)

    def test_csv_with_a_named_data_source_still_uses_the_scratchpad(self):
        out = self.http.post("/api/agent/call", json={"tool": "render_chart", "arguments": {
            "data_source": "Sample retail", "sql": "SELECT sales_channel, SUM(total_revenue) AS revenue FROM uploaded_data GROUP BY 1", "csv": SALES}}).json()["data"]
        self.assertEqual(out["data_origin"]["kind"], "context")
        self.assertNotIn("Sample retail", json.dumps(out))


if __name__ == "__main__":
    unittest.main()
