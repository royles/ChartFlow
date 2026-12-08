"""Find out why an Impala HTTP endpoint hangs up, step by step.

impyla reports "RemoteDisconnected: Remote end closed connection without response" for many different problems: a wrong
port, a TLS setting that does not match the server, a wrong HTTP path, or a gateway that refuses the sign-in. This tries
each layer on its own, with plain sockets, and says which one fails.
"""

import base64
import http.client
import socket
import ssl

TIMEOUT = 8
_PATHS = ("cliservice", "hs2", "")
_HANGUP = ("remotedisconnected", "closed connection without response", "connection reset", "badstatusline", "eof occurred",
           "connection aborted", "broken pipe", "http code 404", "404: not found")


def looks_like_hangup(text: str) -> bool:
    lowered = str(text).lower()
    return any(marker in lowered for marker in _HANGUP)


def _is_trino(host: str, port: int, use_ssl: bool, verify: bool) -> bool:
    """Trino coordinators answer GET /v1/info with JSON that names the node version."""
    try:
        if use_ssl:
            context = ssl.create_default_context()
            if not verify:
                context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
            conn = http.client.HTTPSConnection(host, port, timeout=TIMEOUT, context=context)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
        conn.request("GET", "/v1/info")
        response = conn.getresponse()
        body = response.read(4096).decode("utf-8", "replace")
        conn.close()
        return response.status == 200 and "nodeVersion" in body
    except (http.client.HTTPException, OSError):
        return False


def diagnose(config: dict, username: str = "", password: str = "") -> str:
    """A short plain-language finding about the connection, or '' when nothing useful was found."""
    host, port = str(config.get("host") or ""), int(config.get("port") or 443)
    use_ssl, verify = bool(config.get("use_ssl", True)), bool(config.get("verify_ssl", True))
    path = str(config.get("http_path") or "cliservice").strip("/")
    try:
        sock = socket.create_connection((host, port), TIMEOUT)
    except OSError as exc:
        return f"{host}:{port} cannot be reached ({_why(exc)}). Check the host name, the port and that this app may connect out to it."

    try:
        if use_ssl:
            context = ssl.create_default_context()
            if not verify:
                context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
            try:
                wrapped = context.wrap_socket(sock, server_hostname=host)
            except ssl.SSLCertVerificationError as exc:
                return (f"The TLS certificate was refused ({_why(exc)}). Switch off Verify TLS certificate for this data source, "
                        "or make sure the issuing CA is trusted by this app.")
            except (ssl.SSLError, OSError) as exc:
                if "WRONG_VERSION_NUMBER" in str(exc) or "wrong version" in str(exc).lower():
                    return f"{host}:{port} is not serving TLS. Switch off Use TLS (SSL) for this data source."
                return f"The TLS handshake with {host}:{port} failed ({_why(exc)}). Check the port, and the Use TLS setting."
            wrapped.close()
    finally:
        sock.close()

    outcomes = {candidate: _post(host, port, candidate, use_ssl, verify, username, password) for candidate in _unique((path, *_PATHS))}
    mine = outcomes[path]
    if isinstance(mine, int):
        if mine in (401, 403):
            return f"The server answered {mine} at /{path}: the user name or password was refused. Use the workload user name and password."
        if mine == 404:
            if _is_trino(host, port, use_ssl, verify):
                return f"{host}:{port} is a Trino coordinator, not an Impala endpoint. Choose Trino as the kind of data source."
            works = [name for name, outcome in outcomes.items() if isinstance(outcome, int) and outcome != 404]
            return f"The server answered 404 at /{path}: the HTTP path is wrong." + (
                f" /{works[0]} answers, so try that." if works else " No usual path answers, so check that the host is the Impala virtual warehouse's own (from its JDBC URL).")
        return ""  # the endpoint answers; the problem is later, so keep the original error
    works = [name for name, outcome in outcomes.items() if isinstance(outcome, int) and outcome != 404]
    if works:
        return f"The server hangs up at /{path} but answers at /{works[0]}. Set HTTP path to {works[0] or 'the root'}."
    return (
        f"The server accepted the connection on {host}:{port} but hung up on every request. This usually means the host or port is "
        "not the Impala virtual warehouse's HTTP endpoint (copy the host from its JDBC URL, use port 443 and HTTP path cliservice), "
        "or that a gateway in front of it is refusing this app. Ask your administrator to check that this app's address may connect."
    )


def _post(host: str, port: int, path: str, use_ssl: bool, verify: bool, username: str, password: str):
    """The HTTP status of a bare thrift POST, or the name of the error."""
    try:
        if use_ssl:
            context = ssl.create_default_context()
            if not verify:
                context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
            conn = http.client.HTTPSConnection(host, port, timeout=TIMEOUT, context=context)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
        headers = {"Content-Type": "application/x-thrift", "Accept": "application/x-thrift"}
        if username:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        conn.request("POST", "/" + path, body=b"", headers=headers)
        status = conn.getresponse().status
        conn.close()
        return status
    except (http.client.HTTPException, OSError) as exc:
        return type(exc).__name__


def _unique(items) -> list:
    return list(dict.fromkeys(items))


def _why(exc: Exception) -> str:
    return " ".join(str(getattr(exc, "reason", None) or exc).split())[:160]
