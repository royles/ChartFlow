"""The inferred schema: links between tables, bronze/silver/gold layers, and keeping it with the data source."""

import os
import tempfile
import unittest

import httpx

os.environ.setdefault("CHARTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="chartflow-test-"))

from backend import schema_infer as si
from tests.helpers import shared_app_server

S, I, D, T = "VARCHAR", "INTEGER", "DOUBLE", "TIMESTAMP"


def table(schema, name, columns, sample=None):
    return {"id": name, "schema": schema, "table": name, "columns": [{"name": c, "type": t} for c, t in columns], "sample": sample or []}


MEDALLION = [
    table("raw", "orders", [("order_id", S), ("order_date", S), ("customer_id", S), ("amount", S), ("_ingested_at", T), ("_source_file", S)]),
    table("raw", "customers", [("customer_id", S), ("name", S), ("_ingested_at", T)]),
    table("clean", "orders", [("order_id", I), ("order_date", "DATE"), ("customer_id", I), ("amount", D), ("updated_at", T), ("is_deleted", "BOOLEAN")]),
    table("clean", "customers", [("customer_id", I), ("name", S), ("city", S)]),
    table("mart", "fact_sales", [("order_id", I), ("customer_key", I), ("product_key", I), ("revenue", D), ("quantity", I)]),
    table("mart", "dim_customer", [("customer_key", I), ("name", S), ("city", S)]),
    table("mart", "dim_product", [("product_key", I), ("product_name", S)]),
    table("mart", "daily_revenue_summary", [("day", "DATE"), ("total_revenue", D), ("avg_order_value", D), ("order_count", I)]),
]


class InferTests(unittest.TestCase):
    def setUp(self):
        self.model = si.infer(MEDALLION)
        self.links = {(r["from"], r["from_column"], r["to"], r["to_column"]): r for r in self.model["relationships"]}

    def test_links_follow_key_names(self):
        link = self.links[("mart.fact_sales", "customer_key", "mart.dim_customer", "customer_key")]
        self.assertEqual((link["kind"], link["status"]), ("many-to-one", "inferred"))
        self.assertGreaterEqual(link["confidence"], 0.8)
        self.assertIn("same name as the key", link["reasons"][0])

    def test_the_same_key_in_two_stages_is_a_weaker_one_to_one_link_even_if_retyped(self):
        link = self.links[("clean.orders", "order_id", "raw.orders", "order_id")]
        self.assertEqual(link["kind"], "one-to-one")
        self.assertLess(link["confidence"], 0.6)

    def test_layers_come_from_schema_and_table_names_and_columns(self):
        layers = {name: entry["layer"] for name, entry in self.model["tables"].items()}
        self.assertEqual(layers["raw.orders"], "bronze")
        self.assertEqual(layers["clean.customers"], "silver")
        self.assertEqual(layers["mart.fact_sales"], "gold")
        self.assertEqual(layers["mart.daily_revenue_summary"], "gold")
        self.assertTrue(self.model["tables"]["raw.orders"]["layer_reasons"])
        self.assertTrue(any("ingestion" in reason for reason in self.model["tables"]["raw.orders"]["layer_reasons"]))

    def test_roles_and_lineage(self):
        tables = self.model["tables"]
        self.assertEqual(tables["mart.fact_sales"]["role"], "fact")
        self.assertEqual(tables["mart.dim_product"]["role"], "dimension")
        self.assertEqual(tables["clean.orders"]["sources"], ["raw.orders"])
        self.assertEqual(tables["mart.dim_customer"]["sources"], ["clean.customers"])

    def test_no_evidence_means_no_layer(self):
        plain = [table("main", "orders", [("order_id", I), ("store_id", I), ("revenue", D)]), table("main", "stores", [("store_id", I), ("name", S)])]
        model = si.infer(plain)
        self.assertIsNone(model["tables"]["main.orders"]["layer"])
        self.assertEqual(model["relationships"][0]["to"], "main.stores")

    def test_a_schema_lends_its_layer_to_undecided_tables(self):
        tables = [table("gold", "revenue", [("a", I)]), table("gold", "things", [("a", I)]), table("gold", "stuff", [("a", I)])]
        model = si.infer(tables)
        self.assertEqual({e["layer"] for e in model["tables"].values()}, {"gold"})

    def test_what_people_decided_survives_inferring_again(self):
        first = si.infer(MEDALLION)
        first["relationships"][0]["status"] = "rejected"
        first["relationships"][1]["status"] = "confirmed"
        first["tables"]["raw.orders"]["layer_set"] = "silver"
        again = si.infer(MEDALLION, first)
        statuses = {r["id"]: r["status"] for r in again["relationships"]}
        self.assertEqual(statuses[first["relationships"][0]["id"]], "rejected")
        self.assertEqual(statuses[first["relationships"][1]["id"]], "confirmed")
        self.assertEqual(si.effective_layer(again["tables"]["raw.orders"]), "silver")
        self.assertEqual(again["tables"]["raw.orders"]["layer"], "bronze")
        self.assertNotIn(first["relationships"][0]["id"], [r["id"] for r in si.live_links(again)])


class SchemaApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.http = httpx.Client(base_url=cls.app.url, timeout=60)
        cls.source = cls.http.get("/api/data-sources").json()["data_sources"][0]["id"]

    @classmethod
    def tearDownClass(cls):
        cls.http.close()

    def view(self):
        return self.http.get(f"/api/data-sources/{self.source}/schema").json()

    def test_the_sample_source_links_orders_to_its_dimensions_and_is_kept_with_the_source(self):
        self.http.post(f"/api/data-sources/{self.source}/refresh", headers={"X-Upload-Id": "t"})
        model = self.view()
        ids = {t["name"]: tid for tid, t in model["tables"].items()}
        pairs = {(r["from"], r["from_column"], r["to"]) for r in model["relationships"]}
        self.assertIn(("main.orders", "store_id", "main.stores"), pairs)
        self.assertIn(("main.orders", "product_id", "main.products"), pairs)
        self.assertIn(("main.orders", "customer_id", "main.customers"), pairs)
        self.assertEqual(model["tables"][ids["main.orders"]]["role"], "fact")
        self.assertEqual(model["tables"][ids["main.stores"]]["key_column"], "store_id")
        self.assertIsNone(model["tables"][ids["main.orders"]]["layer"])

        link = next(r for r in model["relationships"] if r["from_column"] == "store_id")
        patched = self.http.patch(f"/api/data-sources/{self.source}/schema/links", json={"id": link["id"], "status": "rejected"}).json()
        self.assertEqual(next(r for r in patched["relationships"] if r["id"] == link["id"])["status"], "rejected")
        layered = self.http.patch(f"/api/data-sources/{self.source}/schema/tables/{ids['main.stores']}", json={"layer": "gold"}).json()
        self.assertEqual(layered["tables"][ids["main.stores"]]["layer"], "gold")
        self.assertEqual(self.http.patch(f"/api/data-sources/{self.source}/schema/tables/{ids['main.stores']}", json={"layer": "platinum"}).status_code, 400)

        self.http.post(f"/api/data-sources/{self.source}/refresh", headers={"X-Upload-Id": "t2"})
        after = self.view()
        self.assertEqual(next(r for r in after["relationships"] if r["id"] == link["id"])["status"], "rejected")
        self.assertEqual(after["tables"][ids["main.stores"]]["layer"], "gold")

        described = self.http.post("/api/agent/call", json={"tool": "describe_data_source", "arguments": {"data_source": self.source}}).json()["data"]
        rels = {(r["from"], r["to"]) for r in described["relationships"]}
        self.assertIn(("main.orders.product_id", "main.products.product_id"), rels)
        self.assertNotIn(("main.orders.store_id", "main.stores.store_id"), rels, "rejected links are not offered to agents")
        stores = next(t for t in described["tables"] if t["table"] == "stores")
        self.assertEqual(stores["layer"], "gold")
        orders = next(t for t in described["tables"] if t["table"] == "orders")
        self.assertTrue(any("product_id -> main.products.product_id" in text for text in orders["links"]))

        self.http.patch(f"/api/data-sources/{self.source}/schema/links", json={"id": link["id"], "status": "inferred"})
        self.http.patch(f"/api/data-sources/{self.source}/schema/tables/{ids['main.stores']}", json={"layer": "auto"})


if __name__ == "__main__":
    unittest.main()
