"""Recommendations for how to configure sign-in to a warehouse, shown beside the connection form as it is edited.

Two layers. `rules` are instant and need no model: they know what Cloudera's guidance says about Impala and Hive virtual
warehouses, Data Hub and Trino. `ask_llm` sends the form's non-secret settings (and the last test's error) to the
configured LLM for further, specific suggestions. Passwords and tokens are never sent, and neither is whether one is set.
"""

import logging
import re

from backend import model_settings, models, planner
from backend.errors import BadRequest

log = logging.getLogger("chartflow")

_SAFE_KEYS = ("host", "port", "http_path", "database", "catalog", "schema", "auth", "use_ssl", "verify_ssl", "do_as", "do_as_name", "data_connection")
_URL = re.compile(r"(?:https?|ftp)://\S+|www\.\S+", re.I)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _item(text: str, level: str = "tip") -> dict:
    return {"text": text, "level": level}


def rules(kind: str, config: dict, secrets_set: dict | None = None, test: dict | None = None) -> list[dict]:
    """Recommendations that follow from the settings alone. With `secrets_set` None, nothing about a password or token being set is said."""
    checked = secrets_set is not None
    secrets_set = secrets_set or {}
    host = str(config.get("host") or "").lower()
    auth = str(config.get("auth") or "")
    ssl = bool(config.get("use_ssl", True))
    path = str(config.get("http_path") or "").strip("/")
    user = str(config.get("username") or "")
    out: list[dict] = []
    if config.get("data_connection"):
        return [_item("The Cloudera AI data connection holds the credentials, so nothing is entered here. Only an admin's data sources can use one.", "info")]
    if not host:
        return out
    if kind == "impala":
        if auth == "ldap":
            if _EMAIL.match(user):
                out.append(_item("Use the CDP workload user name, not an email address, with the workload password. Set the workload password in the Management Console under your user profile.", "warn"))
            elif not user:
                out.append(_item("Enter your workload user name. A machine user is recommended for a shared data source.", "warn"))
            if checked and not secrets_set.get("password"):
                out.append(_item("Enter the workload password, or set CDW_PASSWORD in the app environment.", "warn"))
        elif auth == "jwt":
            out.append(_item("For JWT sign-in leave the user name and password blank. The token is sent as the credential.", "tip"))
            if checked and not secrets_set.get("token"):
                out.append(_item("Paste the JWT token, or set CDW_JWT in the app environment. Tokens expire: expect to refresh it.", "warn"))
        elif auth == "none":
            out.append(_item("No authentication works only for an endpoint that does not ask for a sign-in. Cloudera Data Warehouse and Data Hub endpoints do, so choose user name or JWT.", "warn"))
        if not ssl:
            out.append(_item("Cloudera endpoints over HTTP transport expect TLS on port 443. Switch Use TLS on unless this is a local test endpoint.", "warn"))
        if not config.get("verify_ssl", True) and ssl:
            out.append(_item("Certificate checking is off. That is fine to get started, but traffic can then be intercepted. Turn it on once the connection works (it needs impyla 0.23 or later).", "info"))
        if "master" in host and path in ("", "cliservice"):
            out.append(_item("A Data Hub master host needs its own HTTP path from the JDBC URL, such as my-cluster/cdp-proxy-api/hive, not cliservice.", "warn"))
        if ".dw." in host and path not in ("", "cliservice"):
            out.append(_item("A Data Warehouse virtual warehouse normally uses the HTTP path cliservice. Check this one against the JDBC URL.", "info"))
        if config.get("do_as"):
            out.append(_item("Running queries as the signed-in user needs the service account to be allowed to delegate (impala.doas.user), or the test will fail.", "info"))
    else:
        if config.get("do_as"):
            out.append(_item("With do-as, Trino sees the signed-in user's name (X-Trino-User). It must be a user your access control allows to run queries, and the account that signs in needs an impersonation rule for it.", "info"))
        if auth == "basic":
            if not ssl:
                out.append(_item("Trino refuses user name and password sign-in over plain HTTP. Switch Use TLS on, or choose No authentication for an HTTP-only coordinator.", "warn"))
            if checked and not secrets_set.get("password"):
                out.append(_item("Enter the password for this Trino user.", "warn"))
        elif auth == "jwt":
            out.append(_item("Trino JWT sign-in also needs TLS. The user name is optional: the token carries the identity.", "tip"))
            if not ssl:
                out.append(_item("Switch Use TLS on: Trino does not accept a token over plain HTTP.", "warn"))
        elif auth == "none" and ssl:
            out.append(_item("A coordinator with authentication switched off normally speaks HTTP. If the connection is refused, try turning Use TLS off.", "info"))
        if ssl and not config.get("verify_ssl", True):
            out.append(_item("Certificate checking is off. Turn it on once the connection works.", "info"))
    detail = str((test or {}).get("detail") or "")
    if test and not test.get("ok") and detail:
        lowered = detail.lower()
        if "401" in lowered or "invalid credentials" in lowered or "unauthorized" in lowered:
            out.append(_item("The endpoint was reached but refused the sign-in: re-enter the password or token and check the user name.", "warn"))
        if "404" in lowered:
            out.append(_item("A 404 means the host answered but not at this HTTP path. Check the path against the JDBC URL.", "warn"))
    return out


_PROMPT = """You help a person connect a data-analysis app to a Cloudera or Trino warehouse. Suggest how to configure the sign-in (authorisation).

Kind of data source: {kind} ({label})
Settings entered (credentials are never shown to you):
{settings}
User name looks like an email address: {email}.
{test}
Already suggested by fixed rules (do not repeat these):
{known}

Facts you can rely on:
- Cloudera Data Warehouse Impala and Hive virtual warehouses are both reached with the Impala kind, over HTTP transport, port 443, TLS on, HTTP path cliservice. The host and path come from the warehouse's JDBC URL.
- Cloudera Data Hub endpoints use the httpPath from their JDBC URL (for example my-cluster/cdp-proxy-api/hive).
- Impala sign-in is either the CDP workload user name and password (LDAP), or a JWT token with the user name and password left blank. A Cloudera machine user is recommended for shared data sources.
- Trino user name and password, or JWT, both need TLS. Without authentication Trino normally runs over HTTP.

Reply with ONE JSON object and nothing else: {{"suggestions": ["...", "..."]}}
Give at most 4 short, specific, actionable suggestions (one sentence each) about THIS configuration and, if a test failed, about its error. Do not include web addresses, do not ask for secrets, and do not repeat the fixed rules. If the configuration already looks right, return {{"suggestions": []}}."""


def ask_llm(kind: str, config: dict, test: dict | None = None, known: list[dict] | None = None) -> list[dict]:
    """Further recommendations from the configured LLM. Raises BadRequest when no LLM is set."""
    cfg = model_settings.load()
    if not model_settings.llm_enabled(cfg):
        raise BadRequest("No LLM is configured. Set one on the Models page to get more suggestions.")
    shown = {key: config[key] for key in _SAFE_KEYS if key in config and config[key] not in ("", None)}
    detail = str((test or {}).get("detail") or "")
    outcome = f"Last connection test: {'passed' if test.get('ok') else 'FAILED with: ' + detail[:400]}" if test else "No connection test has been run yet."
    prompt = _PROMPT.format(
        kind=kind, label={"impala": "Cloudera Data Warehouse (Impala or Hive) or Data Hub", "trino": "Trino"}.get(kind, kind),
        settings="\n".join(f"- {key}: {value}" for key, value in shown.items()) or "- (nothing yet)",
        email="yes" if _EMAIL.match(str(config.get("username") or "")) else "no", test=outcome,
        known="\n".join(f"- {item['text']}" for item in known or []) or "- (none)",
    )
    try:
        reply = planner.parse_json(models.generate(cfg, prompt))
    except BadRequest:
        raise
    except Exception as exc:
        log.info("auth advice failed: %s", exc)
        raise BadRequest("The LLM could not be reached just now.") from exc
    return clean(reply.get("suggestions"), known)


def clean(items, known: list[dict] | None = None) -> list[dict]:
    """Keep up to four short plain-text suggestions: no links, nothing already said."""
    seen = {" ".join(item["text"].lower().split()) for item in known or []}
    out: list[dict] = []
    for item in items if isinstance(items, list) else []:
        text = " ".join(_URL.sub("", str(item)).split())[:260]
        if len(text) < 8 or " ".join(text.lower().split()) in seen:
            continue
        seen.add(" ".join(text.lower().split()))
        out.append({"text": text, "level": "llm"})
        if len(out) == 4:
            break
    return out


def advise(payload: dict, use_llm: bool) -> dict:
    kind = str(payload.get("kind") or "")
    if kind not in ("impala", "trino"):
        return {"rules": [], "llm": [], "llm_enabled": False, "llm_error": ""}
    raw = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    config = {key: raw.get(key) for key in (*_SAFE_KEYS, "username") if key in raw}
    secrets_set = {name: bool((payload.get("secrets_set") or {}).get(name)) for name in ("password", "token")}
    test = payload.get("test") if isinstance(payload.get("test"), dict) else None
    fixed = rules(kind, config, secrets_set, test)
    for_llm = rules(kind, config, None, test)
    out = {"rules": fixed, "llm": [], "llm_enabled": model_settings.llm_enabled(), "llm_error": ""}
    if use_llm and config.get("host") and out["llm_enabled"]:
        try:
            out["llm"] = ask_llm(kind, config, test, for_llm)
        except BadRequest as exc:
            out["llm_error"] = str(exc)
    return out
