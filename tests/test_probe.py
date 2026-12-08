"""Why does an Impala HTTP endpoint hang up? The probe names the layer that fails."""

import http.server
import socket
import threading
import unittest

from backend import probe, warehouse


class _Server:
    def __init__(self, handler=None, raw=None):
        if raw:
            self.sock = socket.socket()
            self.sock.bind(("127.0.0.1", 0))
            self.sock.listen(5)
            self.port = self.sock.getsockname()[1]
            threading.Thread(target=self._raw, args=(raw,), daemon=True).start()
        else:
            self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            self.port = self.httpd.server_address[1]
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.raw = raw

    def _raw(self, action):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            action(conn)

    def close(self):
        (self.sock if self.raw else self.httpd).close() if self.raw else (self.httpd.shutdown(), self.httpd.server_close())


def handler(statuses, info=b""):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if info and self.path == "/v1/info" else 404)
            self.send_header("Content-Length", str(len(info) if info else 0))
            self.end_headers()
            if info and self.path == "/v1/info":
                self.wfile.write(info)

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(statuses.get(self.path.strip("/"), 404))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    return Handler


def config(port, **extra):
    return {"host": "127.0.0.1", "port": port, "use_ssl": False, "http_path": "cliservice", **extra}


class ProbeTests(unittest.TestCase):
    def test_recognises_hang_ups(self):
        self.assertTrue(probe.looks_like_hangup("http.client.RemoteDisconnected: Remote end closed connection without response"))
        self.assertFalse(probe.looks_like_hangup("Invalid credentials"))

    def test_unreachable_port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.assertIn("cannot be reached", probe.diagnose(config(port)))

    def test_server_that_hangs_up_on_everything(self):
        server = _Server(raw=lambda conn: conn.close())
        try:
            found = probe.diagnose(config(server.port))
            self.assertIn("hung up on every request", found)
            self.assertIn("cliservice", found)
        finally:
            server.close()

    def test_plain_http_where_tls_is_expected(self):
        server = _Server(handler({"cliservice": 200}))
        try:
            found = probe.diagnose(config(server.port, use_ssl=True))
            self.assertIn("not serving TLS", found)
            self.assertIn("Use TLS", found)
        finally:
            server.close()

    def test_refused_sign_in(self):
        server = _Server(handler({"cliservice": 401}))
        try:
            self.assertIn("401", probe.diagnose(config(server.port), "ana", "wrong"))
        finally:
            server.close()

    def test_wrong_http_path_points_at_the_right_one(self):
        server = _Server(handler({"hs2": 200}))
        try:
            found = probe.diagnose(config(server.port))
            self.assertIn("404", found)
            self.assertIn("/hs2", found)
        finally:
            server.close()

    def test_a_trino_host_is_named_as_such(self):
        server = _Server(handler({}, info=b'{"nodeVersion": {"version": "450"}, "starting": false}'))
        try:
            self.assertIn("Trino coordinator", probe.diagnose(config(server.port)))
        finally:
            server.close()

    def test_a_404_is_worth_diagnosing(self):
        self.assertTrue(probe.looks_like_hangup("HTTP code 404: Not Found"))

    def test_a_working_endpoint_has_nothing_to_add(self):
        server = _Server(handler({"cliservice": 200}))
        try:
            self.assertEqual(probe.diagnose(config(server.port)), "")
        finally:
            server.close()


class TestConnectionTests(unittest.TestCase):
    def test_a_hang_up_is_explained_in_the_result(self):
        server = _Server(raw=lambda conn: conn.close())
        try:
            result = warehouse.test(
                "impala",
                {"host": "127.0.0.1", "port": server.port, "http_path": "cliservice", "use_ssl": False, "auth": "ldap", "username": "ana", "database": "default"},
                {"password": "pw"},
            )
        finally:
            server.close()
        self.assertFalse(result["ok"])
        self.assertIn("hung up on every request", result["detail"])
        self.assertIn("The driver said", result["detail"])
        self.assertNotIn("pw", result["detail"].replace("password", ""))


if __name__ == "__main__":
    unittest.main()


class SignInHintTests(unittest.TestCase):
    def test_a_401_gets_sign_in_advice(self):
        server = _Server(handler({"cliservice": 401}))
        try:
            result = warehouse.test(
                "impala",
                {"host": "127.0.0.1", "port": server.port, "http_path": "cliservice", "use_ssl": False, "auth": "ldap", "username": "ana", "database": "default"},
                {"password": "pw"},
            )
        finally:
            server.close()
        self.assertFalse(result["ok"])
        self.assertIn("workload user name", result["detail"])
