"""Sign-in, roles per surface, personal tokens, the MCP OAuth flow, and do-as."""

import asyncio
from contextlib import closing
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

import httpx

os.environ.setdefault("CHARTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="chartflow-test-"))

from backend import security, warehouse
from backend.errors import BadRequest
from backend.security import routes, store
from tests.helpers import shared_app_server

PASSWORD = "correct horse battery"
CHART_SQL = "SELECT category, SUM(revenue) AS revenue FROM orders o JOIN products p ON p.product_id = o.product_id GROUP BY 1"


def make_user(name, roles):
    if store.get_user(name) is None:
        store.create_user(name, PASSWORD, roles)


def as_user(name, roles=("ux", "api", "mcp")):
    return security.Principal(name, frozenset(roles), "mcp", "token")


class SecuredAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["CHARTFLOW_AUTH"] = "on"
        cls.app = shared_app_server()
        make_user("boss", ["admin", "ux", "api", "mcp"])
        make_user("chris-royles", ["ux", "api", "mcp"])
        make_user("viewer", ["ux"])
        make_user("robot", ["api"])
        make_user("dana", ["ux", "mcp"])

    @classmethod
    def tearDownClass(cls):
        os.environ["CHARTFLOW_AUTH"] = "off"

    def client(self):
        return httpx.Client(base_url=self.app.url, timeout=60, follow_redirects=False)

    def login(self, name):
        http = self.client()
        reply = http.post("/api/auth/login", json={"username": name, "password": PASSWORD})
        self.assertEqual(reply.status_code, 200, reply.text)
        http.headers["X-CSRF-Token"] = reply.json()["csrf"]
        return http

    def token(self, name, audience):
        with closing(self.login(name)) as http:
            reply = http.post("/api/auth/tokens", json={"name": "test", "audience": audience})
            self.assertEqual(reply.status_code, 201, reply.text)
            return reply.json()["token"]

    def source_id(self, http):
        return http.get("/api/data-sources").json()["data_sources"][0]["id"]

    # --- UX ----------------------------------------------------------------------------------

    def test_api_needs_sign_in(self):
        with self.client() as http:
            self.assertEqual(http.get("/api/health").status_code, 200)
            self.assertEqual(http.get("/api/data-sources").status_code, 401)
            self.assertEqual(http.get("/api/auth/session").json()["user"], None)

    def test_password_sign_in_session_and_csrf(self):
        with self.client() as http:
            wrong = http.post("/api/auth/login", json={"username": "viewer", "password": "nope-nope-nope"})
            self.assertEqual(wrong.status_code, 400)
        http = self.login("viewer")
        cookie = next(c for c in http.cookies.jar if c.name == "chartflow_session")
        self.assertTrue(cookie.has_nonstandard_attr("HttpOnly"))
        self.assertEqual(http.get("/api/auth/session").json()["user"]["username"], "viewer")
        self.assertEqual(http.get("/api/data-sources").status_code, 200)
        source = self.source_id(http)
        no_csrf = http.post(f"/api/data-sources/{source}/find", json={"question": "revenue"}, headers={"X-CSRF-Token": ""})
        self.assertEqual(no_csrf.status_code, 403)
        self.assertEqual(http.post(f"/api/data-sources/{source}/find", json={"question": "revenue"}).status_code, 200)
        http.post("/api/auth/logout")
        self.assertEqual(http.get("/api/data-sources").status_code, 401)

    def test_roles_decide_the_surface_and_admin_pages(self):
        with self.client() as http:
            self.assertEqual(http.post("/api/auth/login", json={"username": "robot", "password": PASSWORD}).status_code, 403)
        with closing(self.login("viewer")) as http:
            self.assertEqual(http.put("/api/models", json={}).status_code, 403)
            self.assertEqual(http.get("/api/audit").status_code, 403)
            self.assertEqual(http.get("/api/auth/users").status_code, 403)
            self.assertEqual(http.post("/api/auth/tokens", json={"audience": ["mcp"]}).status_code, 403)
        with closing(self.login("boss")) as http:
            self.assertEqual(http.get("/api/auth/users").status_code, 200)
            self.assertEqual(http.patch("/api/auth/users/boss", json={"roles": ["ux"]}).status_code, 400)

    # --- ownership -------------------------------------------------------------------------

    def make_source(self, http, name, visibility=None, **config):
        body = {"name": name, "kind": "trino", "config": {"host": "trino.example.com", "catalog": "hive", "username": "svc", **config}}
        if visibility:
            body["visibility"] = visibility
        reply = http.post("/api/data-sources", json=body)
        self.assertEqual(reply.status_code, 201, reply.text)
        return reply.json()

    def test_users_see_only_their_own_and_public_data_sources(self):
        with closing(self.login("chris-royles")) as chris, closing(self.login("viewer")) as viewer, closing(self.login("boss")) as boss:
            mine = self.make_source(chris, "Chris warehouse")
            self.assertEqual((mine["owner"], mine["visibility"], mine["can_edit"]), ("chris-royles", "private", True))
            path = f"/api/data-sources/{mine['id']}"
            self.assertNotIn(mine["id"], [s["id"] for s in viewer.get("/api/data-sources").json()["data_sources"]])
            for reply in (
                viewer.get(path),
                viewer.get(f"{path}/tables"),
                viewer.post(f"{path}/find", json={"question": "revenue"}),
                viewer.post(f"{path}/query", json={"sql": "SELECT 1"}),
                viewer.patch(path, json={"name": "Taken"}),
                viewer.delete(path),
                viewer.post(f"{path}/refresh"),
                viewer.post("/api/data-sources/test", json={"id": mine["id"], "kind": "trino", "config": {"host": "evil.example.com", "catalog": "x", "username": "svc"}}),
            ):
                self.assertEqual(reply.status_code, 404, reply.text)
            listed = {s["id"]: s for s in boss.get("/api/data-sources").json()["data_sources"]}
            self.assertTrue(listed[mine["id"]]["can_edit"])
            self.assertEqual(boss.patch(path, json={"description": "Checked by an admin"}).status_code, 200)
            self.assertEqual(self.make_source(viewer, "Chris warehouse")["owner"], "viewer")

    def test_public_data_sources_are_used_by_all_and_changed_by_the_owner(self):
        with closing(self.login("chris-royles")) as chris, closing(self.login("viewer")) as viewer, closing(self.login("boss")) as boss:
            shared = self.make_source(chris, "Chris shared warehouse")
            path = f"/api/data-sources/{shared['id']}"
            self.assertEqual(chris.patch(path, json={"visibility": "public"}).json()["visibility"], "public")
            self.assertFalse(viewer.get(path).json()["can_edit"])
            self.assertEqual(viewer.get(f"{path}/tables").status_code, 200)
            for reply in (
                viewer.patch(path, json={"name": "Taken"}),
                viewer.delete(path),
                viewer.post(f"{path}/refresh"),
                viewer.post(f"{path}/tables/all", json={"included": False}),
                viewer.post("/api/data-sources/test", json={"id": shared["id"], "kind": "trino", "config": {"host": "evil.example.com", "catalog": "x", "username": "svc"}}),
            ):
                self.assertEqual(reply.status_code, 403, reply.text)
            sample = self.source_id(viewer)
            self.assertEqual(viewer.patch(f"/api/data-sources/{sample}", json={"name": "Mine now"}).status_code, 403)
            self.assertEqual(chris.patch(path, json={"owner": "viewer"}).status_code, 403)
            self.assertEqual(boss.patch(path, json={"owner": "nobody-here"}).status_code, 400)
            self.assertEqual(boss.patch(path, json={"owner": "viewer"}).json()["owner"], "viewer")
            self.assertTrue(viewer.get(path).json()["can_edit"])
            self.assertFalse(chris.get(path).json()["can_edit"])

    def test_only_admin_sources_use_the_apps_own_credentials(self):
        with closing(self.login("chris-royles")) as chris, closing(self.login("boss")) as boss:
            body = {"name": "Via data connection", "kind": "impala", "config": {"data_connection": "cdw-impala"}}
            self.assertEqual(chris.post("/api/data-sources", json=body).status_code, 403)
            self.assertEqual(boss.post("/api/data-sources", json=body).status_code, 201)
            with mock.patch.dict(os.environ, {"CDW_PASSWORD": "app-password"}):
                theirs = self.make_source(chris, "Chris no password")
                admins = self.make_source(boss, "Admin env password")
                self.assertFalse(chris.get(f"/api/data-sources/{theirs['id']}").json()["password_set"])
                self.assertTrue(boss.get(f"/api/data-sources/{admins['id']}").json()["password_set"])
        with mock.patch.dict(os.environ, {"CDW_PASSWORD": "app-password"}):
            config = warehouse.check_config("impala", {"host": "impala.example.com", "username": "svc"})
            with self.assertRaises(BadRequest):
                warehouse.build_engine("impala", config, {}, app_credentials=False)

    def test_mcp_sees_the_same_data_sources_as_the_user(self):
        with closing(self.login("chris-royles")) as chris:
            private = self.make_source(chris, "Chris private for MCP")
        token = self.token("dana", ["mcp"])
        listed = json.loads(asyncio.run(self.call_mcp(token, "list_data_sources", {})).content[0].text)
        names = [s["name"] for s in listed["data_sources"]]
        self.assertIn("Sample retail", names)
        self.assertNotIn(private["name"], names)
        described = asyncio.run(self.call_mcp(token, "describe_data_source", {"data_source": private["id"]}))
        self.assertTrue(described.is_error)

    def test_the_store_applies_the_same_rules(self):
        from backend import service
        from backend.errors import Forbidden

        sample = self.sample_id()
        token = security.set_current(security.Principal("viewer", frozenset({"ux"}), "ux", "session"))
        try:
            with self.assertRaises(Forbidden):
                service._update_owned(sample, {"name": "Renamed by someone else"})
            before = service.list_tables(sample)
            service._update_tables(sample, {"included": 0})
            self.assertEqual([t["included"] for t in service.list_tables(sample)], [t["included"] for t in before])
        finally:
            security.reset_current(token)

    # --- REST API ----------------------------------------------------------------------------

    def test_api_tokens_are_scoped_to_their_audience(self):
        api_token = self.token("chris-royles", ["api"])
        with self.client() as http:
            ok = http.get("/api/data-sources", headers={"Authorization": f"Bearer {api_token}"})
            self.assertEqual(ok.status_code, 200)
            bad = http.get("/api/data-sources", headers={"Authorization": "Bearer cf_pat_nonsense"})
            self.assertEqual(bad.status_code, 401)
            self.assertIn('error="invalid_token"', bad.headers["www-authenticate"])
            on_mcp = http.post("/mcp", headers={"Authorization": f"Bearer {api_token}"}, json={})
            self.assertEqual(on_mcp.status_code, 401)

    # --- MCP ---------------------------------------------------------------------------------

    def test_mcp_needs_a_bearer_token_and_points_to_the_metadata(self):
        with self.client() as http:
            reply = http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            self.assertEqual(reply.status_code, 401)
            self.assertIn("resource_metadata=", reply.headers["www-authenticate"])
            self.assertIn("/.well-known/oauth-protected-resource/mcp", reply.headers["www-authenticate"])
        with closing(self.login("viewer")) as viewer:
            self.assertEqual(viewer.post("/mcp", json={}).status_code, 401)

    def test_mcp_identity_reaches_the_tools(self):
        token = self.token("chris-royles", ["mcp"])
        result = asyncio.run(self.call_mcp(token, "render_chart", {"data_source": self.sample_id(), "sql": CHART_SQL}))
        interaction = json.loads(result.content[-1].text)["interaction_id"]
        with closing(self.login("boss")) as admin:
            self.assertEqual(admin.get(f"/api/interactions/{interaction}").json()["username"], "chris-royles")
        with closing(self.login("viewer")) as other:
            self.assertEqual(other.get(f"/api/interactions/{interaction}").status_code, 404)

    def sample_id(self):
        with closing(self.login("boss")) as http:
            return self.source_id(http)

    async def call_mcp(self, token, tool, arguments):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        client = httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60)
        async with client, streamable_http_client(f"{self.app.url}/mcp", http_client=client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool(tool, arguments)

    def test_oauth_flow_for_mcp_clients(self):
        with self.client() as http:
            resource = http.get("/.well-known/oauth-protected-resource/mcp").json()
            self.assertTrue(resource["resource"].endswith("/mcp"))
            meta = http.get("/.well-known/oauth-authorization-server").json()
            self.assertEqual(meta["code_challenge_methods_supported"], ["S256"])
            self.assertEqual(
                http.post("/oauth/register", json={"redirect_uris": ["javascript:alert(1)"]}).json()["error"], "invalid_redirect_uri"
            )
            client = http.post("/oauth/register", json={"client_name": "Test agent", "redirect_uris": ["http://127.0.0.1:9/cb"]}).json()
            verifier = secrets.token_urlsafe(48)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            params = {
                "response_type": "code", "client_id": client["client_id"], "redirect_uri": "http://127.0.0.1:9/cb", "state": "xyz",
                "code_challenge": challenge, "code_challenge_method": "S256", "resource": resource["resource"],
            }
            page = http.get("/oauth/authorize", params=params)
            self.assertEqual(page.status_code, 200)
            self.assertIn("Test agent", page.text)
            self.assertEqual(http.get("/oauth/authorize", params={**params, "redirect_uri": "https://evil.example/cb"}).status_code, 400)
            wrong = http.post("/oauth/authorize", data={**params, "username": "chris-royles", "password": "wrong-password", "action": "allow"})
            self.assertEqual(wrong.status_code, 400)
            no_role = http.post("/oauth/authorize", data={**params, "username": "viewer", "password": PASSWORD, "action": "allow"})
            self.assertIn("does not have the mcp role", no_role.text)
            allowed = http.post("/oauth/authorize", data={**params, "username": "chris-royles", "password": PASSWORD, "action": "allow"})
            self.assertEqual(allowed.status_code, 303)
            query = parse_qs(urlparse(allowed.headers["location"]).query)
            self.assertEqual(query["state"], ["xyz"])
            exchange = {
                "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": "http://127.0.0.1:9/cb",
                "client_id": client["client_id"], "resource": resource["resource"],
            }
            self.assertEqual(http.post("/oauth/token", data={**exchange, "code_verifier": "x" * 43}).json()["error"], "invalid_grant")
            allowed = http.post("/oauth/authorize", data={**params, "username": "chris-royles", "password": PASSWORD, "action": "allow"})
            exchange["code"] = parse_qs(urlparse(allowed.headers["location"]).query)["code"][0]
            tokens = http.post("/oauth/token", data={**exchange, "code_verifier": verifier}).json()
            self.assertEqual(tokens["token_type"], "Bearer")
            self.assertEqual(http.post("/oauth/token", data={**exchange, "code_verifier": verifier}).json()["error"], "invalid_grant")
            on_api = http.get("/api/data-sources", headers={"Authorization": f"Bearer {tokens['access_token']}"})
            self.assertEqual(on_api.status_code, 401)
            refreshed = http.post("/oauth/token", data={
                "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client["client_id"],
            }).json()
            self.assertIn("access_token", refreshed)
            reused = http.post("/oauth/token", data={
                "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client["client_id"],
            }).json()
            self.assertEqual(reused["error"], "invalid_grant")
        result = asyncio.run(self.call_mcp(refreshed["access_token"], "list_data_sources", {}))
        self.assertFalse(result.is_error)

    def test_admins_make_tokens_for_service_accounts(self):
        with closing(self.login("boss")) as admin:
            made = admin.post("/api/auth/tokens", json={"username": "robot", "audience": ["api"]})
            self.assertEqual(made.status_code, 201, made.text)
            self.assertEqual(made.json()["username"], "robot")
            self.assertEqual(admin.post("/api/auth/tokens", json={"username": "robot", "audience": ["mcp"]}).status_code, 403)
        with closing(self.login("chris-royles")) as other:
            self.assertEqual(other.post("/api/auth/tokens", json={"username": "robot", "audience": ["api"]}).status_code, 403)
        with self.client() as http:
            reply = http.get("/api/data-sources", headers={"Authorization": f"Bearer {made.json()['token']}"})
            self.assertEqual(reply.status_code, 200)

    def test_revoked_and_disabled_tokens_stop_working(self):
        token = self.token("chris-royles", ["api"])
        with closing(self.login("chris-royles")) as http:
            mine = [t for t in http.get("/api/auth/tokens").json()["tokens"] if t["audience"] == ["api"]]
            self.assertEqual(http.delete(f"/api/auth/tokens/{mine[0]['id']}").status_code, 204)
        with self.client() as http:
            self.assertEqual(http.get("/api/data-sources", headers={"Authorization": f"Bearer {token}"}).status_code, 401)


class DoAsTests(unittest.TestCase):
    def run_as(self, name, func):
        token = security.set_current(as_user(name) if name else None)
        try:
            return func()
        finally:
            security.reset_current(token)

    def test_the_signed_in_user_is_the_do_as_user(self):
        source = {"kind": "trino", "config": {"do_as": True}}
        self.assertEqual(self.run_as("chris-royles", lambda: warehouse.do_as_user_for(source)), "chris-royles")
        with self.assertRaises(BadRequest):
            self.run_as("", lambda: warehouse.do_as_user_for(source))
        self.assertEqual(self.run_as("chris-royles", lambda: warehouse.do_as_user_for({"kind": "trino", "config": {}})), "")
        self.assertEqual(self.run_as("chris-royles", lambda: warehouse.do_as_user_for({"kind": "sample", "config": {"do_as": True}})), "")

    def test_the_user_name_can_be_sent_in_a_short_form(self):
        for form, expected in (("exact", "Chris.Royles@Example.com"), ("short", "Chris.Royles"), ("short_lower", "chris.royles")):
            source = {"kind": "trino", "config": {"do_as": True, "do_as_name": form}}
            self.assertEqual(self.run_as("Chris.Royles@Example.com", lambda: warehouse.do_as_user_for(source)), expected)
        with self.assertRaises(BadRequest):
            warehouse.check_config("trino", {"host": "t.example.com", "catalog": "hive", "username": "svc", "do_as_name": "other"})

    def test_a_permission_error_says_who_it_ran_as(self):
        hint = warehouse.do_as_hint('TrinoUserError(name=PERMISSION_DENIED, message="Access Denied: Cannot execute query")', "chris")
        self.assertIn("'chris'", hint)
        self.assertIn("access control refused that user name", hint)
        self.assertIn("impersonation rule", warehouse.do_as_hint("Access Denied: User svc cannot impersonate user chris", "chris"))
        self.assertEqual(warehouse.do_as_hint("Access Denied", ""), "")

    def test_config_keeps_the_do_as_switch(self):
        config = warehouse.check_config("trino", {"host": "trino.example.com", "catalog": "hive", "username": "svc", "do_as": True})
        self.assertTrue(config["do_as"])
        self.assertFalse(warehouse.check_config("trino", {"host": "t.example.com", "catalog": "hive", "username": "svc"})["do_as"])

    def test_trino_sends_the_end_user_and_signs_in_as_the_service_account(self):
        config = warehouse.check_config("trino", {"host": "trino.example.com", "catalog": "hive", "username": "svc", "do_as": True})
        with mock.patch.object(warehouse, "create_engine") as create:
            warehouse.build_engine("trino", config, {"password": "pw"}, do_as_user="chris-royles")
        url, kwargs = create.call_args.args[0], create.call_args.kwargs
        self.assertEqual(url.username, "svc")
        self.assertEqual(kwargs["connect_args"]["user"], "chris-royles")

    def test_impala_sessions_carry_impala_doas_user(self):
        calls = []

        class Inner:
            def cursor(self, user=None, configuration=None, **kwargs):
                calls.append(configuration)
                return "cursor"

        connection = warehouse.DoAsConnection(Inner(), "chris-royles")
        connection.cursor()
        connection.cursor(configuration={"MEM_LIMIT": "1g"})
        self.assertEqual(calls, [{"impala.doas.user": "chris-royles"}, {"MEM_LIMIT": "1g", "impala.doas.user": "chris-royles"}])

    def test_impala_engine_wraps_connections_when_do_as_is_on(self):
        config = warehouse.check_config("impala", {"host": "impala.example.com", "username": "svc", "do_as": True})
        engine = warehouse.build_engine("impala", config, {"password": "pw"}, do_as_user="chris-royles")
        fake = mock.MagicMock()
        with mock.patch.object(engine.dialect.dbapi, "connect", return_value=fake):
            raw = engine.pool._creator(None) if engine.pool._creator.__code__.co_argcount else engine.pool._creator()
        self.assertIsInstance(raw, warehouse.DoAsConnection)
        engine.dispose()

    def test_unsafe_user_names_are_not_passed_down(self):
        with self.assertRaises(BadRequest):
            warehouse.check_do_as_user("bob; DROP")


class MigrationTests(unittest.TestCase):
    def test_existing_data_sources_belong_to_the_admin_and_stay_public(self):
        import sqlite3

        from backend import db

        folder = tempfile.mkdtemp(prefix="chartflow-migrate-")
        with sqlite3.connect(os.path.join(folder, "chartflow.db")) as conn:
            conn.execute(
                "CREATE TABLE data_sources (id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', "
                "kind TEXT NOT NULL, dialect TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}', refreshed_at TEXT, created_at TEXT NOT NULL)"
            )
            conn.execute("INSERT INTO data_sources (id, name, kind, dialect, created_at) VALUES ('s1', 'Old', 'trino', 'trino', 'now')")
        with mock.patch.dict(os.environ, {"CHARTFLOW_DATA_DIR": folder}):
            row = db.one("SELECT owner, visibility FROM data_sources WHERE id = 's1'")
        self.assertEqual((row["owner"], row["visibility"]), ("admin", "public"))


class BootstrapTests(unittest.TestCase):
    def test_first_start_creates_an_admin(self):
        folder = tempfile.mkdtemp(prefix="chartflow-boot-")
        with mock.patch.dict(os.environ, {"CHARTFLOW_DATA_DIR": folder, "CHARTFLOW_AUTH": "on", "CHARTFLOW_ADMIN_PASSWORD": PASSWORD}):
            security.bootstrap()
            user = store.authenticate("admin", PASSWORD)
            self.assertIsNotNone(user)
            self.assertEqual(set(user["roles"].split(",")), {"admin", "ux", "api", "mcp"})
            security.bootstrap()
            self.assertEqual(store.count_users(), 1)

    def test_a_short_configured_password_still_works(self):
        folder = tempfile.mkdtemp(prefix="chartflow-boot-")
        with mock.patch.dict(os.environ, {"CHARTFLOW_DATA_DIR": folder, "CHARTFLOW_AUTH": "on", "CHARTFLOW_ADMIN_USER": "chris", "CHARTFLOW_ADMIN_PASSWORD": "short"}):
            security.bootstrap()
            self.assertIsNotNone(store.authenticate("chris", "short"))

    def test_an_invalid_admin_name_is_reported_not_raised(self):
        folder = tempfile.mkdtemp(prefix="chartflow-boot-")
        with mock.patch.dict(os.environ, {"CHARTFLOW_DATA_DIR": folder, "CHARTFLOW_AUTH": "on", "CHARTFLOW_ADMIN_USER": "Chris Royles", "CHARTFLOW_ADMIN_PASSWORD": PASSWORD}):
            with mock.patch("builtins.print") as printed:
                security.bootstrap()
            self.assertEqual(store.count_users(), 0)
            self.assertIn("could not create the first admin user", printed.call_args[0][0])
            with self.assertRaisesRegex(security.BadRequest, "application log"):
                routes.check_credentials("Chris Royles", PASSWORD, "127.0.0.1")

    def test_sign_in_recreates_the_admin_after_the_store_is_deleted(self):
        folder = tempfile.mkdtemp(prefix="chartflow-boot-")
        with mock.patch.dict(os.environ, {"CHARTFLOW_DATA_DIR": folder, "CHARTFLOW_AUTH": "on", "CHARTFLOW_ADMIN_PASSWORD": PASSWORD}):
            security.bootstrap()
            os.remove(os.path.join(folder, "security.db"))
            self.assertEqual(routes.check_credentials("admin", PASSWORD, "127.0.0.1")["username"], "admin")

    def test_passwords_are_hashed(self):
        stored = store.hash_password(PASSWORD)
        self.assertTrue(re.match(r"^scrypt\$", stored))
        self.assertNotIn(PASSWORD, stored)
        self.assertTrue(store.verify_password(PASSWORD, stored))
        self.assertFalse(store.verify_password("other password", stored))


if __name__ == "__main__":
    unittest.main()
