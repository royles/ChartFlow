"""Listing the catalogs and schemas a connection form could pick."""

import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("CHARTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="chartflow-test-"))

from backend import service, warehouse
from backend.errors import BadRequest


class Engine:
    def dispose(self):
        pass


class ChoicesTests(unittest.TestCase):
    def run_choices(self, kind, config, what, rows=None, error=None):
        asked = []

        def fake_rows(engine, sql):
            asked.append(sql)
            if error:
                raise BadRequest(error)
            return [(name,) for name in rows or []]

        with mock.patch.object(warehouse, "build_engine", return_value=Engine()), mock.patch.object(warehouse, "_rows", fake_rows):
            return warehouse.choices(kind, config, {}, True, what), asked

    def test_trino_catalogs_hide_system_ones(self):
        out, asked = self.run_choices("trino", {"host": "h"}, "catalogs", ["system", "tpch", "hive", "jmx"])
        self.assertEqual((out["ok"], out["names"], asked), (True, ["hive", "tpch"], ["SHOW CATALOGS"]))

    def test_trino_schemas_come_from_the_chosen_catalog(self):
        out, asked = self.run_choices("trino", {"host": "h", "catalog": "hive"}, "schemas", ["sales", "information_schema", "Default"])
        self.assertEqual(out["names"], ["Default", "sales"])
        self.assertEqual(asked, ['SHOW SCHEMAS FROM "hive"'])

    def test_trino_schemas_need_a_catalog(self):
        out, asked = self.run_choices("trino", {"host": "h"}, "schemas")
        self.assertFalse(out["ok"])
        self.assertEqual(asked, [])

    def test_impala_lists_databases_and_has_no_catalogs(self):
        out, asked = self.run_choices("impala", {"host": "h"}, "schemas", ["default", "sales", "_impala_builtins"])
        self.assertEqual((out["names"], asked), (["default", "sales"], ["SHOW DATABASES"]))
        self.assertEqual(self.run_choices("impala", {"host": "h"}, "catalogs")[0]["names"], [])

    def test_a_refusal_is_a_result_not_an_error(self):
        out, _ = self.run_choices("trino", {"host": "h", "catalog": "x"}, "schemas", error="Access Denied")
        self.assertEqual((out["ok"], out["names"]), (False, []))
        self.assertIn("Access Denied", out["detail"])

    def test_the_form_check_allows_no_catalog_only_when_browsing(self):
        form = {"host": "h", "username": "u"}
        with self.assertRaises(BadRequest):
            warehouse.check_config("trino", form)
        self.assertEqual(warehouse.check_config("trino", form, browsing=True)["catalog"], "")

    def test_the_sample_source_lists_its_schemas(self):
        reply = service.connection_choices({"kind": "sample", "what": "schemas"})
        self.assertTrue(reply["ok"], reply)
        self.assertIn("main", reply["names"])


if __name__ == "__main__":
    unittest.main()
