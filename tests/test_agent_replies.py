"""Model replies are read the way models actually write them, so a usable answer is not lost as an unknown action."""

import unittest

from backend.planner import action_of, parse_json


class ParseReplyTests(unittest.TestCase):
    def test_multi_line_sql_inside_the_json_string(self):
        reply = '{"action": "final", "sql": "SELECT month,\n  SUM(revenue) AS revenue\nFROM orders GROUP BY 1", "chart": {"type": "auto"}, "assumptions": []}'
        got = parse_json(reply)
        self.assertEqual(got["action"], "final")
        self.assertIn("SUM(revenue)", got["sql"])

    def test_an_unreadable_object_is_skipped_whole_not_mined_for_its_chart(self):
        reply = '{"action": "final", "sql": "SELECT 1" "chart": {"type": "auto"}} then {"action": "sql", "sql": "SELECT 2"}'
        self.assertEqual(parse_json(reply)["sql"], "SELECT 2")

    def test_reasoning_and_trailing_commas(self):
        reply = '<think>first {"action": "describe"}</think>\n```json\n{"action": "final", "sql": "SELECT 1", "chart": {},}\n```'
        self.assertEqual(parse_json(reply)["action"], "final")


class ActionTests(unittest.TestCase):
    def test_named_actions_and_aliases(self):
        self.assertEqual(action_of({"action": "final", "sql": "SELECT 1"}), "final")
        self.assertEqual(action_of({"type": "describe", "tables": ["a.b"]}), "describe")
        self.assertEqual(action_of({"action": {"type": "sql", "sql": "SELECT 1"}}), "sql")
        self.assertEqual(action_of({"action": "query", "sql": "SELECT 1"}), "sql")

    def test_missing_action_is_inferred(self):
        self.assertEqual(action_of({"sql": "SELECT 1", "chart": {"type": "auto"}}), "final")
        self.assertEqual(action_of({"sql": "SELECT 1"}), "final")
        self.assertEqual(action_of({"sql": "SELECT 1", "purpose": "check values"}), "sql")
        self.assertEqual(action_of({"tables": ["a.b"]}), "describe")
        self.assertEqual(action_of({"chart": {"type": "bar"}}), "")


if __name__ == "__main__":
    unittest.main()
