"""Suggested first questions: plain words, never table or column names."""

import time
import unittest

import httpx

from backend import starters
from tests import fake_openai
from tests.helpers import Server, shared_app_server

TABLES = [
    {"table": "dim_cust", "columns": [{"name": "cust_id", "type": "bigint"}, {"name": "cust_segment", "type": "varchar"}, {"name": "signup_dt", "type": "date"}, {"name": "ltv_amt", "type": "double"}]},
    {"table": "fct_ord_items", "columns": [{"name": "ord_id", "type": "bigint"}, {"name": "item_qty", "type": "integer"}, {"name": "net_rev", "type": "double"}, {"name": "ord_dt", "type": "date"}, {"name": "sales_channel", "type": "varchar"}, {"name": "ship_region", "type": "varchar"}]},
]


class PlainWordsTests(unittest.TestCase):
    def test_technical_names_become_words(self):
        self.assertEqual(starters.words("dim_cust_segment"), "customer segment")
        self.assertEqual(starters.words("fct_ord_items"), "order items")
        self.assertEqual(starters.words("ltv_amt"), "ltv amount")
        self.assertEqual(starters.words("shipRegion"), "ship region")

    def test_basic_questions_use_words_not_names(self):
        questions = starters.basic(TABLES)
        self.assertGreaterEqual(len(questions), 3)
        for question in questions:
            self.assertNotRegex(question, r"[_]|\bdim\b|\bfct\b|\bdt\b|\bamt\b|\bqty\b|\bord\b|\bcust\b", question)
        self.assertTrue(any("over time" in q for q in questions))
        self.assertTrue(any(q.startswith("Which") for q in questions))

    def test_questions_cover_different_tables_first(self):
        questions = starters.basic(TABLES)
        self.assertIn("net revenue", questions[0])
        self.assertIn("ltv amount", questions[1])

    def test_technical_questions_are_recognised(self):
        technical = starters._technical_names(TABLES)
        self.assertTrue(starters._is_technical("Show net_rev by region", technical))
        self.assertTrue(starters._is_technical("What is in fct_ord_items?", technical))
        self.assertTrue(starters._is_technical("Count of cust_segment", technical))
        self.assertTrue(starters._is_technical("SELECT everything", technical))
        self.assertFalse(starters._is_technical("Which customer segment has the highest lifetime value?", technical))


class StarterApiTests(unittest.TestCase):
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

    def set_llm(self, on):
        body = {
            "openai": {"base_url": self.fake.url + "/v1", "api_key": "sk-test"},
            "llm": {"provider": "openai" if on else "none", "model": "fake"},
            "judge": {"provider": "none", "model": ""},
        }
        self.assertEqual(self.http.put("/api/models", json=body).status_code, 200)

    def wait(self):
        for _ in range(100):
            reply = self.http.get(f"/api/data-sources/{self.source}/starter-questions").json()
            if reply["state"] != "generating":
                return reply
            time.sleep(0.1)
        self.fail("suggestions were not made")

    def test_the_model_writes_questions_and_technical_ones_are_dropped(self):
        self.set_llm(True)
        self.assertIn(self.http.post(f"/api/data-sources/{self.source}/starter-questions").status_code, (200,))
        reply = self.wait()
        self.assertEqual(reply["origin"], "llm")
        self.assertEqual(len(reply["questions"]), 3)
        self.assertNotIn("Show order_date by store_region", reply["questions"])
        self.assertTrue(all("_" not in q for q in reply["questions"]))

    def test_without_a_model_basic_questions_are_made_from_the_columns(self):
        self.set_llm(False)
        self.http.post(f"/api/data-sources/{self.source}/starter-questions")
        reply = self.wait()
        self.assertEqual(reply["origin"], "basic")
        self.assertGreaterEqual(len(reply["questions"]), 3)
        self.assertTrue(all("_" not in q for q in reply["questions"]))


if __name__ == "__main__":
    unittest.main()
