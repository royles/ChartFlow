"""The SQL guard, per dialect: one SELECT, known tables, no file or system access, a row limit."""

import unittest

from backend import sql_guard
from backend.errors import BadRequest

ALLOWED = [{"schema_name": "sales", "table_name": "orders"}, {"schema_name": "sales", "table_name": "stores"}]


def check(sql, dialect, schema="sales", catalog="", rows=100):
    return sql_guard.check(sql, dialect, ALLOWED, schema, catalog, rows)


class GuardTests(unittest.TestCase):
    def test_valid_select_gets_a_limit_in_every_dialect(self):
        for dialect in ("trino", "impala", "duckdb"):
            out = check("SELECT region, SUM(amount) FROM sales.orders o JOIN stores s ON o.id = s.id GROUP BY 1", dialect)
            self.assertIn("LIMIT 100", out.sql.upper(), dialect)
            self.assertTrue(out.limited)

    def test_an_existing_limit_is_kept(self):
        out = check("SELECT * FROM orders LIMIT 10", "impala")
        self.assertIn("LIMIT 10", out.sql.upper())
        self.assertFalse(out.limited)

    def test_cte_and_union_are_allowed(self):
        check("WITH t AS (SELECT * FROM orders) SELECT * FROM t", "trino")
        check("SELECT id FROM orders UNION ALL SELECT id FROM stores", "impala")

    def test_impala_and_trino_specific_syntax_parses(self):
        check("SELECT trunc(order_date, 'MONTH') AS m, COUNT(*) FROM orders GROUP BY 1", "impala")
        check("SELECT date_trunc('month', order_date) AS m, approx_distinct(id) FROM orders GROUP BY 1", "trino")

    def test_writes_and_ddl_are_refused(self):
        for sql in (
            "DROP TABLE orders",
            "DELETE FROM orders",
            "INSERT INTO orders VALUES (1)",
            "CREATE TABLE x AS SELECT * FROM orders",
            "UPDATE orders SET a = 1",
            "TRUNCATE TABLE orders",
            "SET x = 1",
        ):
            for dialect in ("trino", "impala"):
                with self.assertRaises(BadRequest, msg=f"{dialect}: {sql}"):
                    check(sql, dialect)

    def test_several_statements_are_refused(self):
        with self.assertRaises(BadRequest):
            check("SELECT 1 FROM orders; SELECT 2 FROM orders", "trino")

    def test_unknown_tables_are_refused(self):
        for sql in ("SELECT * FROM secrets", "SELECT * FROM other.orders", "SELECT * FROM information_schema.tables"):
            with self.assertRaises(BadRequest, msg=sql):
                check(sql, "impala")

    def test_unknown_tables_in_subqueries_are_refused(self):
        with self.assertRaises(BadRequest):
            check("SELECT * FROM orders WHERE id IN (SELECT id FROM secrets)", "trino")

    def test_a_cte_name_is_not_mistaken_for_a_table(self):
        check("WITH recent AS (SELECT * FROM orders) SELECT * FROM recent", "impala")

    def test_empty_and_unparseable_sql_is_refused(self):
        for sql in ("", "   ", "SELEC nonsense FROM"):
            with self.assertRaises(BadRequest):
                check(sql, "trino")


if __name__ == "__main__":
    unittest.main()


TYPED = [
    {"schema_name": "sales", "table_name": "cars", "columns": [{"name": "vin", "type": "varchar"}, {"name": "price", "type": "double"}, {"name": "owner_id", "type": "bigint"}]},
    {"schema_name": "sales", "table_name": "owners", "columns": [{"name": "id", "type": "bigint"}, {"name": "email", "type": "varchar"}]},
]


class RealDataTests(unittest.TestCase):
    def run_check(self, sql, dialect="trino"):
        return sql_guard.check(sql, dialect, TYPED, "sales", "", 100)

    def test_real_columns_and_joins_pass(self):
        self.run_check("SELECT c.vin, o.email AS owner_email, SUM(c.price) AS total FROM cars c JOIN owners o ON c.owner_id = o.id GROUP BY 1, 2")

    def test_typed_in_values_are_refused(self):
        for sql in ("SELECT 'WVWZZZ' AS vin FROM cars", "SELECT vin, 42 AS price FROM cars", "SELECT * FROM (VALUES ('a')) AS t(vin)", "SELECT 1"):
            with self.assertRaises(BadRequest, msg=sql):
                self.run_check(sql)

    def test_aggregates_and_labels_derived_from_data_pass(self):
        self.run_check("SELECT CASE WHEN price > 10 THEN 'high' ELSE 'low' END AS band, COUNT(*) AS cars FROM cars GROUP BY 1")

    def test_filter_subqueries_may_select_constants(self):
        self.run_check("SELECT vin FROM cars c WHERE EXISTS (SELECT 1 FROM owners o WHERE o.id = c.owner_id)")

    def test_a_column_renamed_as_another_column_is_refused(self):
        with self.assertRaisesRegex(BadRequest, "different column"):
            self.run_check("SELECT o.email AS vin FROM owners o")

    def test_a_join_on_unrelated_types_is_refused(self):
        with self.assertRaisesRegex(BadRequest, "same kind of value"):
            self.run_check("SELECT c.vin FROM cars c JOIN owners o ON c.vin = o.id")
        with self.assertRaisesRegex(BadRequest, "same kind of value"):
            self.run_check("SELECT vin FROM cars JOIN owners ON vin = owners.id")


class LenientTests(unittest.TestCase):
    SQL = "SELECT date_format(date_parse(sale_date, '%c/%e/%Y'), '%Y-%m') AS month, CAST(price AS DOUBLE) AS p FROM t GROUP BY 1"

    def test_trino_parsing_returns_null_for_bad_values(self):
        softer = sql_guard.lenient(self.SQL, "trino")
        self.assertIn("TRY(DATE_PARSE(sale_date", softer)
        self.assertIn("TRY_CAST(price AS DOUBLE)", softer)

    def test_already_safe_or_other_dialects_are_left_alone(self):
        safe = "SELECT try(date_parse(a, '%Y')) AS y FROM t"
        self.assertNotIn("TRY(TRY(", sql_guard.lenient(safe, "trino").upper())
        self.assertEqual(sql_guard.lenient(self.SQL, "impala"), self.SQL)
        self.assertEqual(sql_guard.lenient("SELECT 1 AS n FROM t", "trino"), "SELECT 1 AS n FROM t")

    def test_recognises_trino_parse_failures(self):
        self.assertTrue(sql_guard.is_parse_failure('message="Invalid format: "a42CLDR0156661577879108""'))
        self.assertFalse(sql_guard.is_parse_failure("Table not found"))

    def test_a_failing_parse_is_retried_with_bad_values_blank(self):
        from backend import service

        calls = []

        def fake_run(source, sql, cap, timeout=0):
            calls.append(sql)
            if "TRY(" not in sql:
                from backend.errors import BadRequest

                raise BadRequest('The warehouse rejected the query: Invalid format: "a42CLDR"')
            return {"columns": [], "rows": [], "truncated": False}

        original = service.warehouse.run
        service.warehouse.run = fake_run
        try:
            out = service._run_leniently({"dialect": "trino"}, self.SQL, 100)
        finally:
            service.warehouse.run = original
        self.assertTrue(out["lenient"])
        self.assertEqual(len(calls), 2)
