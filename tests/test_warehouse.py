"""Connection settings: validation, secrets kept on the server, and the MCP host allow-list."""

import os
import stat
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("CHARTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="chartflow-wh-"))

from backend import service, warehouse
from backend.errors import BadRequest
from backend.mcp_server import transport_security

IMPALA = {"host": "coordinator-abc.example.com", "database": "sales", "username": "ana", "auth": "ldap"}
TRINO = {"host": "trino.example.com", "catalog": "hive", "schema": "sales", "username": "ana"}


class ImpalaTlsTests(unittest.TestCase):
    def test_new_impyla_gets_verify_cert(self):
        self.assertEqual(warehouse.impala_tls_args({"use_ssl": True, "verify_ssl": True}, has_verify_cert=True), {"verify_cert": True})
        self.assertEqual(warehouse.impala_tls_args({"use_ssl": True, "verify_ssl": False}, has_verify_cert=True), {"verify_cert": False})

    def test_old_impyla_never_gets_verify_cert(self):
        checked = warehouse.impala_tls_args({"use_ssl": True, "verify_ssl": True}, has_verify_cert=False)
        self.assertNotIn("verify_cert", checked)
        self.assertTrue(checked["ca_cert"])  # a CA file is what turns checking on in old versions
        self.assertEqual(warehouse.impala_tls_args({"use_ssl": True, "verify_ssl": False}, has_verify_cert=False), {})

    def test_no_tls_options_without_ssl(self):
        self.assertEqual(warehouse.impala_tls_args({"use_ssl": False}, has_verify_cert=True), {})

    def test_every_option_is_accepted_by_the_installed_impyla(self):
        import inspect

        from impala import dbapi

        accepted = set(inspect.signature(dbapi.connect).parameters)
        for verify in (True, False):
            args = warehouse.impala_tls_args({"use_ssl": True, "verify_ssl": verify})
            self.assertLessEqual(set(args), accepted)

    def test_the_engine_is_built_without_verify_cert_for_an_old_impyla(self):
        config = warehouse.check_config("impala", {**IMPALA})
        for has_verify, expected in ((False, False), (True, True)):
            with mock.patch.object(warehouse, "_impyla_has_verify_cert", return_value=has_verify), \
                    mock.patch.object(warehouse, "create_engine") as create:
                warehouse.build_engine("impala", config, {"password": "pw"}, "x", "", False)
            args = create.call_args.kwargs["connect_args"]
            self.assertEqual("verify_cert" in args, expected)
            self.assertEqual("ca_cert" in args, not expected)


class ConfigTests(unittest.TestCase):
    def test_impala_defaults(self):
        config = warehouse.check_config("impala", IMPALA)
        self.assertEqual((config["port"], config["http_path"], config["use_ssl"]), (443, "cliservice", True))

    def test_hosts_must_be_bare_names(self):
        for host in ("https://x.example.com", "x.example.com/path", ""):
            with self.assertRaises(BadRequest):
                warehouse.check_config("impala", {**IMPALA, "host": host})

    def test_trino_needs_a_catalog_and_user(self):
        with self.assertRaises(BadRequest):
            warehouse.check_config("trino", {**TRINO, "catalog": ""})
        with self.assertRaises(BadRequest):
            warehouse.check_config("trino", {**TRINO, "username": ""})
        warehouse.check_config("trino", {**TRINO, "username": "", "auth": "jwt"})

    def test_unsafe_names_are_refused(self):
        with self.assertRaises(BadRequest):
            warehouse.check_config("impala", {**IMPALA, "database": "x; DROP TABLE y"})

    def test_a_cloudera_ai_data_connection_needs_no_host(self):
        config = warehouse.check_config("impala", {"data_connection": "cdw-impala", "database": "sales"})
        self.assertEqual(config["data_connection"], "cdw-impala")


class SourceTests(unittest.TestCase):
    def test_secrets_are_stored_privately_and_never_returned(self):
        source = service.create_data_source({"name": "Warehouse A", "kind": "trino", "config": TRINO, "secrets": {"password": "hunter2-secret"}})
        self.assertNotIn("hunter2-secret", str(source))
        self.assertTrue(source["password_set"])
        path = warehouse._secrets_path()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(warehouse.get_secrets(source["id"])["password"], "hunter2-secret")
        service.update_data_source(source["id"], {"clear": ["password"]})
        self.assertEqual(warehouse.get_secrets(source["id"]), {})
        service.delete_data_source(source["id"])

    def test_names_are_unique(self):
        service.create_data_source({"name": "Warehouse B", "kind": "trino", "config": TRINO})
        with self.assertRaises(BadRequest):
            service.create_data_source({"name": "warehouse b", "kind": "impala", "config": IMPALA})


class McpHostTests(unittest.TestCase):
    def test_loopback_and_the_cdsw_master_are_allowed(self):
        with mock.patch.dict(os.environ, {"CDSW_MASTER_IP": "10.1.2.3"}, clear=False):
            os.environ.pop("CDSW_APP_PORT", None)
            settings = transport_security()
        self.assertIn("127.0.0.1:*", settings.allowed_hosts)
        self.assertIn("10.1.2.3:*", settings.allowed_hosts)
        self.assertTrue(settings.enable_dns_rebinding_protection)

    def test_on_cloudera_ai_the_platform_host_name_is_accepted(self):
        with mock.patch.dict(os.environ, {"CDSW_APP_PORT": "8100"}, clear=False):
            os.environ.pop("CHARTFLOW_MCP_ALLOWED_HOSTS", None)
            self.assertFalse(transport_security().enable_dns_rebinding_protection)


if __name__ == "__main__":
    unittest.main()
