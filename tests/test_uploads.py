"""CSV brought into a chat: parsed and typed, staged for one user, and queried with or without the data source."""

import os
import tempfile
import unittest

import httpx

os.environ.setdefault("CHARTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="chartflow-test-"))

from backend import uploads
from backend.errors import BadRequest
from tests import fake_openai
from tests.helpers import Server, shared_app_server

SALES = """Order ID,Order Date,Region,Sales Channel,Units Sold,Unit Price,Total Revenue
1001,2026-01-12,Europe,Online,15,120.00,1800.00
1002,2026-01-18,North America,Offline,40,14.50,580.00
1003,2026-02-03,Europe,Online,6,340.00,2040.00
1004,2026-04-14,Asia,Online,22,85.00,1870.00
"""
TARGETS = "region,target\nNorth,100000\nSouth,120000\nEast,90000\nWest,80000\nLondon,200000\n"


class ParseTests(unittest.TestCase):
    def test_columns_get_types_and_safe_names(self):
        parsed = uploads.parse(SALES, "Sales 2026.csv")
        self.assertEqual(parsed["table"], "uploaded_sales_2026")
        types = {c["name"]: c["type"] for c in parsed["columns"]}
        self.assertEqual(types["order_id"], "BIGINT")
        self.assertEqual(types["order_date"], "DATE")
        self.assertEqual(types["unit_price"], "DOUBLE")
        self.assertEqual(types["region"], "VARCHAR")
        self.assertEqual(parsed["rows"][0][:2], [1001, "2026-01-12"])

    def test_codes_and_empty_values_are_not_mangled(self):
        parsed = uploads.parse("zip,amount,note\n00123,\"1,200.50\",\n02134,$80,ok\n")
        types = {c["name"]: c["type"] for c in parsed["columns"]}
        self.assertEqual(types, {"zip": "VARCHAR", "amount": "DOUBLE", "note": "VARCHAR"})
        self.assertEqual(parsed["rows"][0], ["00123", 1200.5, None])

    def test_slash_dates_are_day_first_unless_the_data_says_otherwise(self):
        self.assertEqual(uploads.parse("d\n03/04/2026\n05/06/2026\n")["rows"][0], ["2026-04-03"])
        self.assertEqual(uploads.parse("d\n03/14/2026\n05/06/2026\n")["rows"][0], ["2026-03-14"])

    def test_other_separators_and_reserved_names(self):
        parsed = uploads.parse("date;order\n2026-01-01;5\n2026-01-02;6\n")
        self.assertEqual([c["name"] for c in parsed["columns"]], ["date_value", "order_value"])
        self.assertEqual(uploads.parse("a\tb\n1\t2\n")["columns"][1]["type"], "BIGINT")

    def test_rejects_unusable_data(self):
        with self.assertRaises(BadRequest):
            uploads.parse("just a header\n")
        with self.assertRaises(BadRequest):
            uploads.parse("a,b,c\n1,2\n3\n4,5,6,7,8\n9\n")

    def test_finds_a_table_pasted_into_a_question(self):
        words, table = uploads.extract("Chart revenue, by quarter, stacked by channel\n\n" + SALES)
        self.assertEqual(words, "Chart revenue, by quarter, stacked by channel")
        self.assertEqual(len(table.splitlines()), 5)

    def test_prose_with_commas_is_not_a_table(self):
        question = "Sales by region, by month\nand by channel, too\nplease, thanks"
        self.assertEqual(uploads.extract(question), (question, ""))


class InliningTests(unittest.TestCase):
    def rows(self):
        return [{"table_name": "uploaded_t", "row_count": 2, "columns": [{"name": "a", "type": "BIGINT"}, {"name": "b", "type": "VARCHAR"}],
                 "data": [[1, "it's"], [2, None]]}]

    def test_duckdb_and_trino_use_values(self):
        sql = uploads.with_uploads("SELECT * FROM uploaded_t", self.rows(), "trino")
        self.assertTrue(sql.startswith("WITH uploaded_t AS ("))
        self.assertIn("VALUES", sql)
        self.assertIn("'it''s'", sql)
        self.assertIn("CAST(NULL AS VARCHAR)", sql)

    def test_impala_uses_union_all_and_escapes_backslashes(self):
        rows = self.rows()
        rows[0]["data"][0][1] = "a\\b"
        sql = uploads.with_uploads("SELECT * FROM uploaded_t", rows, "impala")
        self.assertIn("UNION ALL", sql)
        self.assertIn("'a\\\\b'", sql)
        self.assertIn("`a`", sql)

    def test_joins_an_existing_with_clause(self):
        sql = uploads.with_uploads("WITH x AS (SELECT 1 AS n) SELECT * FROM x, uploaded_t", self.rows(), "duckdb")
        self.assertEqual(sql.count("WITH "), 1)
        self.assertIn("),\nx AS (SELECT 1 AS n)", sql)

    def test_impala_refuses_large_blends(self):
        rows = self.rows()
        rows[0]["row_count"] = 5000
        with self.assertRaises(BadRequest):
            uploads.with_uploads("SELECT 1", rows, "impala")


class ChatUploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        cls.http = httpx.Client(base_url=cls.app.url, timeout=60)
        cls.source = cls.http.get("/api/data-sources").json()["data_sources"][0]["id"]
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

    def ask(self, question, **extra):
        response = self.http.post(f"/api/data-sources/{self.source}/ask", json={"question": question, "source": "ui", **extra})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_csv_pasted_into_the_question_is_charted_without_the_warehouse(self):
        out = self.ask("draw a chart of total sales, by quarter, stacked bar by channel\n\n" + SALES)
        self.assertEqual(out["mode"], "llm")
        self.assertEqual(out["question"], "draw a chart of total sales, by quarter, stacked bar by channel")
        self.assertEqual(out["uploads"][0]["table"], "uploaded_data")
        self.assertEqual(out["columns"][0]["name"], "quarter")
        totals = {(row[0][:10], row[1]): row[2] for row in out["rows"]}
        self.assertEqual(totals[("2026-01-01", "Online")], 1800.0 + 2040.0)
        self.assertEqual(totals[("2026-04-01", "Online")], 1870.0)
        self.assertEqual(out["chart"]["type"], "stacked_bar")

    def test_attached_file_goes_to_the_scratchpad_not_the_data_source(self):
        staged = self.http.post("/api/uploads", json={"name": "targets.csv", "content": TARGETS}).json()
        self.assertEqual(staged["table"], "uploaded_targets")
        response = self.http.post(
            f"/api/data-sources/{self.source}/ask", json={"question": "compare revenue with target", "source": "ui", "upload_ids": [staged["id"]]}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("'orders' is not available", response.json()["detail"])

    def test_the_chat_keeps_its_uploads_for_follow_ups(self):
        first = self.ask("chart sales by quarter by channel", files=[{"name": "data.csv", "content": SALES}])
        chat = first["conversation_id"]
        again = self.ask("same again", conversation_id=chat)
        self.assertEqual(again["uploads"][0]["table"], "uploaded_data")
        self.assertEqual(sorted(again["rows"]), sorted(first["rows"]))
        saved = self.http.get(f"/api/conversations/{chat}").json()
        self.assertEqual(saved["uploads"][0]["row_count"], 4)
        self.http.delete(f"/api/conversations/{chat}")
        self.assertEqual(uploads.db.one("SELECT COUNT(*) AS n FROM uploads WHERE conversation_id = ?", (chat,))["n"], 0)

    def test_an_upload_can_be_removed(self):
        staged = self.http.post("/api/uploads", json={"name": "x.csv", "content": TARGETS}).json()
        self.assertEqual(self.http.delete(f"/api/uploads/{staged['id']}").status_code, 204)
        self.assertEqual(self.http.delete(f"/api/uploads/{staged['id']}").status_code, 404)
        response = self.http.post(f"/api/data-sources/{self.source}/ask", json={"question": "anything", "upload_ids": [staged["id"]]})
        self.assertEqual(response.status_code, 400)

    def test_bad_files_are_explained(self):
        response = self.http.post("/api/uploads", json={"name": "x.csv", "content": "only one line"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("header", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
