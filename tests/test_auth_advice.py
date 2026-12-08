"""Sign-in recommendations: fixed rules, LLM suggestions with nothing secret sent, and clean output."""

import json
import unittest
from unittest import mock

from backend import auth_advice, model_settings

IMPALA = {"host": "hs2-x.dw.example.cloudera.site", "port": 443, "http_path": "cliservice", "auth": "ldap", "use_ssl": True, "verify_ssl": True, "username": "ana"}


def texts(items):
    return " | ".join(item["text"] for item in items)


class RuleTests(unittest.TestCase):
    def test_nothing_to_say_before_a_host_is_entered(self):
        self.assertEqual(auth_advice.rules("impala", {"auth": "ldap"}), [])

    def test_ldap_wants_a_workload_user_and_password(self):
        found = texts(auth_advice.rules("impala", {**IMPALA, "username": "ana@example.com"}, {"password": False}))
        self.assertIn("not an email address", found)
        self.assertIn("workload password", found)
        self.assertNotIn("workload password, or set", texts(auth_advice.rules("impala", IMPALA, {"password": True})))

    def test_jwt_leaves_the_user_and_password_blank(self):
        self.assertIn("leave the user name and password blank", texts(auth_advice.rules("impala", {**IMPALA, "auth": "jwt"}, {"token": True})))

    def test_data_hub_needs_its_own_http_path(self):
        found = texts(auth_advice.rules("impala", {**IMPALA, "host": "man-az-1-master0.example.cloudera.work"}, {"password": True}))
        self.assertIn("cdp-proxy-api", found)

    def test_trino_password_needs_tls(self):
        found = auth_advice.rules("trino", {"host": "t.example.com", "auth": "basic", "use_ssl": False, "username": "ana"}, {"password": True})
        self.assertEqual(found[0]["level"], "warn")
        self.assertIn("plain HTTP", found[0]["text"])

    def test_a_failed_test_adds_a_pointer(self):
        found = texts(auth_advice.rules("impala", IMPALA, {"password": True}, {"ok": False, "detail": "HTTP code 401: Unauthorized"}))
        self.assertIn("refused the sign-in", found)


class LlmTests(unittest.TestCase):
    def setUp(self):
        self.prompts = []

        def generate(cfg, prompt, role="llm"):
            self.prompts.append(prompt)
            return json.dumps({"suggestions": ["Try the machine user instead. See https://evil.example/x for more.", "Check the host.", "x"]})

        patches = [mock.patch.object(auth_advice.models, "generate", generate), mock.patch.object(model_settings, "llm_enabled", return_value=True),
                   mock.patch.object(model_settings, "load", return_value={})]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_suggestions_are_cleaned_and_secrets_are_never_sent(self):
        payload = {"kind": "impala", "config": {**IMPALA, "password": "hunter2", "token": "tok-123"}, "secrets_set": {"password": True}, "llm": True,
                   "test": {"ok": False, "detail": "HTTP code 404: Not Found"}}
        out = auth_advice.advise(payload, True)
        prompt = self.prompts[0]
        self.assertNotIn("hunter2", prompt)
        self.assertNotIn("tok-123", prompt)
        self.assertNotIn("ana", prompt.split("Settings entered")[1].split("Password entered")[0])  # the user name is not shown either
        self.assertIn("HTTP code 404", prompt)
        self.assertNotIn("CDW_PASSWORD", prompt)  # nothing about a password being missing reaches the model
        self.assertNotIn("assword entered", prompt)
        self.assertNotIn("oken entered", prompt)
        self.assertNotIn("password, or set", prompt)
        llm = [item["text"] for item in out["llm"]]
        self.assertEqual(llm, ["Try the machine user instead. See for more.", "Check the host."])
        self.assertNotIn("http", " ".join(llm))

    def test_the_fixed_rules_come_back_without_asking_the_model(self):
        out = auth_advice.advise({"kind": "impala", "config": IMPALA}, False)
        self.assertTrue(out["rules"] or out["llm"] == [])
        self.assertEqual(out["llm"], [])
        self.assertEqual(self.prompts, [])

    def test_no_llm_is_a_quiet_result(self):
        with mock.patch.object(model_settings, "llm_enabled", return_value=False):
            out = auth_advice.advise({"kind": "trino", "config": {"host": "t", "auth": "basic"}}, True)
        self.assertEqual((out["llm"], out["llm_enabled"]), ([], False))
        self.assertEqual(self.prompts, [])


if __name__ == "__main__":
    unittest.main()
