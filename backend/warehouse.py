"""Connect to a data warehouse through SQLAlchemy and run read-only queries.

Kinds of data source:

- impala: a Cloudera Data Warehouse Impala virtual warehouse (impyla dialect, HTTP and TLS,
  LDAP or JWT). Instead of credentials it can use a Cloudera AI Data Connection by name.
- trino: a Trino coordinator (trino dialect, HTTPS, basic or JWT).
- sample: the bundled DuckDB retail warehouse, for trying the app without a warehouse.

Passwords and tokens are kept in `connections.json` (mode 0600) in the data directory
and are never returned by the API. CDW_PASSWORD and CDW_JWT are used when nothing is saved,
but only for data sources owned by an admin: they are the app's own sign-in, as are
Cloudera AI Data Connections.
"""

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

import re

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, Engine

from backend import dialects, probe, security, stopping
from backend.datashape import column_dtype, jsonable
from backend.errors import BadRequest
from backend.settings import data_dir

KINDS = {
    "impala": {"label": "Cloudera Data Warehouse: Impala", "dialect": "impala"},
    "trino": {"label": "Trino", "dialect": "trino"},
    "sample": {"label": "Sample retail warehouse (DuckDB)", "dialect": "duckdb"},
}

_lock = threading.Lock()
_engines: dict[str, tuple[str, Engine]] = {}  # "<source id>\0<do-as user>" to (fingerprint, engine)
_MAX_ENGINES = 64
_DO_AS_USER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,127}$")
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="warehouse")


# --- secrets ---------------------------------------------------------------------------------

def _secrets_path():
    return data_dir() / "connections.json"


def _load_secrets() -> dict:
    try:
        return json.loads(_secrets_path().read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save_secrets(values: dict) -> None:
    path = _secrets_path()
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(values, handle, indent=2)
    os.replace(temp, path)


def get_secrets(source_id: str) -> dict:
    return dict(_load_secrets().get(source_id, {}))


def set_secrets(source_id: str, update: dict, clear: list[str] | None = None) -> None:
    """Blank values keep what is saved. `clear` names the secrets to remove."""
    with _lock:
        everything = _load_secrets()
        current = everything.get(source_id, {})
        for key in ("password", "token"):
            value = str(update.get(key) or "").strip()
            if value:
                current[key] = value
        for key in clear or []:
            current.pop(key, None)
        if current:
            everything[source_id] = current
        else:
            everything.pop(source_id, None)
        _save_secrets(everything)


def forget(source_id: str) -> None:
    with _lock:
        everything = _load_secrets()
        if everything.pop(source_id, None) is not None:
            _save_secrets(everything)
    forget_engines(source_id)


def forget_engines(source_id: str) -> None:
    with _lock:
        cached = [_engines.pop(key) for key in list(_engines) if key.startswith(f"{source_id}\0")]
    for item in cached:
        item[1].dispose()


def secrets_status(source_id: str, app_credentials: bool = True) -> dict:
    saved = get_secrets(source_id)
    return {
        "password_set": bool(saved.get("password") or app_credentials and os.environ.get("CDW_PASSWORD")),
        "token_set": bool(saved.get("token") or app_credentials and os.environ.get("CDW_JWT")),
    }


# --- engines ---------------------------------------------------------------------------------

def default_schema(kind: str, config: dict) -> str:
    if kind == "impala":
        return str(config.get("database") or "default")
    if kind == "trino":
        return str(config.get("schema") or "")
    return "main"


def schemas_of(kind: str, config: dict) -> list[str]:
    chosen = [str(item).strip() for item in config.get("schemas") or [] if str(item).strip()]
    return chosen or ([default_schema(kind, config)] if default_schema(kind, config) else [])


def parse_jdbc(url: str) -> dict:
    """The connection details in a Cloudera JDBC URL, as copied from a virtual warehouse or Data Hub endpoint.

    jdbc:hive2://host[:port]/database;transportMode=http;httpPath=cliservice;ssl=true. Only what the URL states is returned.
    """
    text = str(url or "").strip()
    match = re.match(r"^jdbc:(?:hive2|impala)://([^/;?]+)(?:/([^;?]*))?(.*)$", text, re.I)
    if not match:
        raise BadRequest("That does not look like a JDBC URL. It starts jdbc:hive2:// or jdbc:impala://.")
    hostport, database, rest = match.groups()
    host, _, port = hostport.rpartition(":") if re.search(r":\d+$", hostport) else (hostport, "", "")
    out: dict = {"host": host}
    if port:
        out["port"] = int(port)
    if database:
        out["database"] = database
    options = {key.strip().lower(): value.strip() for key, _, value in (part.partition("=") for part in re.split(r"[;?&]", rest) if "=" in part)}
    if options.get("httppath"):
        out["http_path"] = options["httppath"].strip("/")
    if "ssl" in options:
        out["use_ssl"] = options["ssl"].lower() in ("1", "true", "yes")
    if options.get("transportmode", "http" if options.get("httppath") else "binary").lower() != "http":
        raise BadRequest("This URL uses a binary transport. ChartFlow connects over HTTP: copy the JDBC URL of a virtual warehouse or Data Hub endpoint that has transportMode=http.")
    return out


def check_config(kind: str, config: dict, browsing: bool = False) -> dict:
    """Normalise and validate a connection form. Raises BadRequest for anything unusable.

    `browsing` allows a Trino form with no catalog yet, so the catalogs can be listed."""
    if kind not in KINDS:
        raise BadRequest(f"kind must be one of: {', '.join(KINDS)}.")
    if kind == "sample":
        return {}
    if str(config.get("host") or "").strip().lower().startswith("jdbc:"):
        config = {**config, **parse_jdbc(config["host"])}
    text = {key: str(config.get(key) or "").strip() for key in ("host", "database", "catalog", "schema", "http_path", "username", "data_connection")}
    if kind == "impala" and text["data_connection"]:
        out = {"data_connection": text["data_connection"], "database": text["database"]}
    else:
        if not text["host"]:
            raise BadRequest("Enter the host name of the warehouse.")
        if "://" in text["host"] or "/" in text["host"]:
            raise BadRequest("The host is a name such as coordinator-abc.example.com, without https:// or a path.")
        out = {"host": text["host"], "database": text["database"], "username": text["username"]}
    try:
        out["port"] = int(config.get("port") or 443)
    except (TypeError, ValueError):
        raise BadRequest("The port must be a number.") from None
    if kind == "impala":
        out["http_path"] = text["http_path"] or "cliservice"
        out["auth"] = str(config.get("auth") or "ldap")
        if out["auth"] not in ("ldap", "jwt", "none"):
            raise BadRequest("Impala authentication must be ldap, jwt or none.")
        out["use_ssl"] = bool(config.get("use_ssl", True))
    else:
        out["catalog"] = text["catalog"]
        out["schema"] = text["schema"]
        out["auth"] = str(config.get("auth") or "basic")
        if out["auth"] not in ("basic", "jwt", "none"):
            raise BadRequest("Trino authentication must be basic, jwt or none.")
        out["use_ssl"] = bool(config.get("use_ssl", True))
        if not out["catalog"] and not browsing:
            raise BadRequest("Enter the Trino catalog.")
        if not out["username"] and out["auth"] != "jwt":
            raise BadRequest("Enter the user name.")
    out["verify_ssl"] = bool(config.get("verify_ssl", True))
    out["do_as"] = bool(config.get("do_as", False))
    out["do_as_name"] = str(config.get("do_as_name") or "exact")
    if out["do_as_name"] not in DO_AS_NAMES:
        raise BadRequest(f"The do-as user name form must be one of: {', '.join(DO_AS_NAMES)}.")
    schemas = config.get("schemas")
    if isinstance(schemas, str):
        schemas = [part.strip() for part in schemas.split(",")]
    out["schemas"] = [str(item).strip() for item in (schemas or []) if str(item).strip()]
    for value in [out.get("database"), out.get("catalog"), out.get("schema"), *out["schemas"]]:
        if value and not dialects.safe_identifier(value):
            raise BadRequest(f"{value!r} is not a plain database, catalog or schema name.")
    return out


def _fingerprint(kind: str, config: dict, secrets: dict) -> str:
    return hashlib.sha256(json.dumps([kind, config, secrets], sort_keys=True).encode()).hexdigest()


class DoAsConnection:
    """An impyla connection whose sessions run as another user (Impala delegation).

    Each impyla cursor opens a HiveServer2 session; `impala.doas.user` in its
    configuration makes Impala authorise the queries as that user. The service
    account signing in must be allowed to delegate (Impala's
    `--authorized_proxy_user_config`, set by Cloudera Data Warehouse).
    """

    def __init__(self, inner, user: str):
        self._inner, self._user = inner, user

    def cursor(self, *args, **kwargs):
        configuration = dict(kwargs.pop("configuration", None) or {})
        configuration["impala.doas.user"] = self._user
        return self._inner.cursor(*args, configuration=configuration, **kwargs)

    def __getattr__(self, name):
        return getattr(self._inner, name)


DO_AS_NAMES = ("exact", "short", "short_lower")


def do_as_name(user: str, form: str = "exact") -> str:
    """The signed-in user's name as the warehouse knows it: as is, without any @domain, or also in lower case."""
    if form in ("short", "short_lower"):
        user = user.split("@", 1)[0]
    return user.lower() if form == "short_lower" else user


def check_do_as_user(user: str) -> str:
    if not user:
        raise BadRequest("This data source runs queries as the signed-in user (do-as), but nobody is signed in.")
    if not _DO_AS_USER.match(user):
        raise BadRequest(f"{user!r} cannot be passed to the warehouse as a user name.")
    return user


def _impyla_has_verify_cert() -> bool:
    """impyla 0.23 added the verify_cert option; older versions fail with an unexpected keyword argument."""
    try:
        import inspect

        from impala import dbapi

        return "verify_cert" in inspect.signature(dbapi.connect).parameters
    except Exception:
        return True


def impala_tls_args(config: dict, has_verify_cert: bool | None = None) -> dict:
    """The TLS options for impyla. Newer versions take verify_cert; older ones cannot check certificates over HTTP at all."""
    if not config.get("use_ssl", True):
        return {}
    verify = bool(config.get("verify_ssl", True))
    if has_verify_cert is None:
        has_verify_cert = _impyla_has_verify_cert()
    if has_verify_cert:
        return {"verify_cert": verify}
    if not verify:
        return {}
    raise BadRequest(
        "This version of impyla (before 0.23) cannot check the server certificate over an HTTP endpoint, and fails with "
        "'Server authentication is not supported with HTTP endpoints'. Upgrade impyla (pip install -U impyla; this app "
        "pins 0.24.0), or switch off Verify the server certificate for this data source."
    )


def trino_connect_args(config: dict, do_as_user: str = "") -> dict:
    """Trino reads the end user from X-Trino-User (`user`), separately from the account that signs in (`auth`)."""
    args = {"http_scheme": "https" if config.get("use_ssl", True) else "http", "verify": config.get("verify_ssl", True)}
    if do_as_user:
        args["user"] = do_as_user
    return args


def build_engine(kind: str, config: dict, secrets: dict, source_id: str = "", do_as_user: str = "", app_credentials: bool = True) -> Engine:
    """An engine for a data source. With `do_as_user`, queries run as that user on the warehouse.

    Without `app_credentials` the app's own sign-in (CDW_PASSWORD, CDW_JWT, data connections) is not used.
    """
    if kind == "sample":
        from backend import sample_warehouse

        path = sample_warehouse.ensure()
        return create_engine(f"duckdb:///{path}", connect_args={"read_only": True})
    password = secrets.get("password") or (os.environ.get("CDW_PASSWORD", "") if app_credentials else "")
    token = secrets.get("token") or (os.environ.get("CDW_JWT", "") if app_credentials else "")
    if kind == "impala":
        if config.get("data_connection"):
            if not app_credentials:
                raise BadRequest("Only an admin's data sources can use a Cloudera AI data connection.")
            return _data_connection_engine(config["data_connection"], do_as_user)
        args: dict = {"use_http_transport": True, "http_path": config.get("http_path") or "cliservice", "use_ssl": config.get("use_ssl", True)}
        args.update(impala_tls_args(config))
        auth = config.get("auth", "ldap")
        if auth == "ldap":
            if not (config.get("username") and password):
                raise BadRequest("Impala LDAP sign-in needs a user name and the workload password.")
            args["auth_mechanism"] = "LDAP"
        elif auth == "jwt":
            if not token:
                raise BadRequest("Impala JWT sign-in needs a token.")
            args.update(auth_mechanism="JWT", jwt=token)
        else:
            args["auth_mechanism"] = "NOSASL"
        url = URL.create(
            "impala", host=config["host"], port=config["port"], database=config.get("database") or "default",
            username=config.get("username") or None, password=password if auth == "ldap" else None,
        )
        engine = create_engine(url, connect_args=args, pool_pre_ping=True, pool_size=4, max_overflow=2, pool_recycle=900)
        if do_as_user:
            @event.listens_for(engine, "do_connect")
            def _delegate(dialect, _record, cargs, cparams):
                return DoAsConnection(dialect.dbapi.connect(*cargs, **cparams), do_as_user)
        return engine
    if kind == "trino":
        auth = config.get("auth", "basic")
        database = config["catalog"] + (f"/{config['schema']}" if config.get("schema") else "")
        query: dict = {}
        if auth == "jwt":
            if not token:
                raise BadRequest("Trino JWT sign-in needs a token.")
            query["access_token"] = token
        elif auth == "basic" and not password:
            raise BadRequest("Trino basic sign-in needs a password.")
        url = URL.create(
            "trino", host=config["host"], port=config["port"], database=database,
            username=config.get("username") or ("token" if auth == "jwt" else None),
            password=password if auth == "basic" else None, query=query,
        )
        connect_args = trino_connect_args(config, do_as_user)
        return create_engine(url, connect_args=connect_args, pool_pre_ping=True, pool_size=4, max_overflow=2, pool_recycle=900)
    raise BadRequest(f"Unknown kind {kind!r}.")


def _data_connection_engine(name: str, do_as_user: str = "") -> Engine:
    try:
        import cml.data_v1 as cmldata  # only present inside a Cloudera AI runtime
    except ImportError as exc:
        raise BadRequest("Cloudera AI Data Connections are only available when the app runs inside Cloudera AI.") from exc
    try:
        connection = cmldata.get_connection(name)
    except Exception as exc:
        raise BadRequest(f"Could not open the Cloudera AI data connection {name!r}: {exc}") from exc
    if do_as_user:
        return create_engine("impala://", creator=lambda: DoAsConnection(connection.get_base_connection(), do_as_user))
    return create_engine("impala://", creator=lambda: connection.get_base_connection())


def do_as_user_for(source: dict) -> str:
    """The user queries run as on this source: the signed-in user when do-as is on, else "" (the service account)."""
    config = source.get("config") or {}
    if source.get("kind") == "sample" or not config.get("do_as"):
        return ""
    return check_do_as_user(do_as_name(security.current_user(), config.get("do_as_name", "exact")))


def engine_for(source: dict) -> Engine:
    secrets = get_secrets(source["id"])
    config = source["config"] or {}
    user = do_as_user_for(source)
    app_credentials = security.user_is_admin(source.get("owner", ""))
    key = f"{source['id']}\0{user}"
    fingerprint = _fingerprint(source["kind"], {**config, "app_credentials": app_credentials}, secrets)
    with _lock:
        cached = _engines.get(key)
        if cached and cached[0] == fingerprint:
            _engines[key] = _engines.pop(key)  # most recently used last
            return cached[1]
    engine = build_engine(source["kind"], config, secrets, source["id"], user, app_credentials)
    stale = []
    with _lock:
        old = _engines.pop(key, None)
        if old:
            stale.append(old[1])
        _engines[key] = (fingerprint, engine)
        while len(_engines) > _MAX_ENGINES:
            stale.append(_engines.pop(next(iter(_engines)))[1])
    for item in stale:
        item.dispose()
    return engine


# --- running SQL -----------------------------------------------------------------------------

def _execute(engine: Engine, sql: str, max_rows: int, holder: dict) -> dict:
    with engine.connect() as conn:
        result = conn.exec_driver_sql(sql)
        holder["cursor"] = getattr(result, "cursor", None)
        if not result.returns_rows:
            return {"columns": [], "rows": [], "truncated": False}
        names = [str(name) for name in result.keys()]
        fetched = result.fetchmany(max_rows + 1)
        result.close()
    truncated = len(fetched) > max_rows
    fetched = fetched[:max_rows]
    columns = [{"name": name, "dtype": column_dtype([row[i] for row in fetched])} for i, name in enumerate(names)]
    rows = [[jsonable(value) for value in row] for row in fetched]
    return {"columns": columns, "rows": rows, "truncated": truncated}


def run(source: dict, sql: str, max_rows: int, timeout: int = 0) -> dict:
    """Run one query and return {columns: [{name, dtype}], rows, truncated, elapsed_ms}."""
    engine = engine_for(source)
    started = time.monotonic()
    holder: dict = {}
    future = _pool.submit(_execute, engine, sql, max_rows, holder)
    try:
        out = stopping.wait(future, timeout or None)
    except (FutureTimeout, stopping.Stopped) as exc:
        cursor = holder.get("cursor")
        for name in ("cancel", "cancel_operation"):
            action = getattr(cursor, name, None)
            if callable(action):
                try:
                    action()
                except Exception:
                    pass
                break
        if isinstance(exc, stopping.Stopped):
            raise
        raise BadRequest(f"The query ran for more than {timeout} seconds and was cancelled. Aggregate or filter it further.") from None
    except BadRequest:
        raise
    except Exception as exc:
        raise BadRequest(f"The warehouse rejected the query: {_clean_error(exc)}") from exc
    out["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return out


def _clean_error(exc: Exception) -> str:
    text = str(getattr(exc, "orig", None) or exc)
    text = " ".join(text.split())
    return text[:600]


def test(kind: str, config: dict, secrets: dict, app_credentials: bool = True) -> dict:
    """Open a connection and run SELECT 1. A failure is a normal result, not an HTTP error.

    With do-as on, the test runs as the signed-in user, which also checks that the
    service account is allowed to act for them.
    """
    started = time.monotonic()
    engine = None
    user = ""
    try:
        user = do_as_user_for({"kind": kind, "config": config})
        engine = build_engine(kind, config, secrets, do_as_user=user, app_credentials=app_credentials)
        future = _pool.submit(lambda: _scalar(engine, "SELECT 1"))
        future.result(timeout=30)
        detail = f"Connected to {KINDS[kind]['label']}" + (f", running queries as {user}." if user else ".")
        return {"ok": True, "latency_ms": int((time.monotonic() - started) * 1000), "detail": detail}
    except FutureTimeout:
        return {"ok": False, "latency_ms": 30000, "detail": "No answer within 30 seconds. Check the host, port and network access."}
    except Exception as exc:
        detail = _clean_error(exc)
        if kind == "impala" and not config.get("data_connection") and probe.looks_like_hangup(detail):
            try:
                found = probe.diagnose(config, config.get("username") or "", secrets.get("password") or "")
            except Exception:
                found = ""
            detail = f"{found} (The driver said: {detail})" if found else detail
        if kind == "impala" and ("401" in detail or "invalid credentials" in detail.lower()):
            detail += (" The endpoint is reachable, so the sign-in is what was refused. Use the CDP workload user name (not the email address) "
                       "and the workload password, re-enter the password on this data source (a saved one is used before CDW_PASSWORD), "
                       "and if it was just changed, synchronise users for the environment in the Management Console and wait a few minutes.")
        detail += do_as_hint(detail, user)
        return {"ok": False, "latency_ms": int((time.monotonic() - started) * 1000), "detail": _redact(detail, secrets)}
    finally:
        if engine is not None:
            engine.dispose()


def do_as_hint(detail: str, user: str) -> str:
    """With do-as on, say whose name was sent and what a permission error means, since the user name is easy to get wrong."""
    if not user:
        return ""
    lowered = detail.lower()
    out = f" Queries were sent as {user!r}."
    if "cannot impersonate" in lowered or "impersonat" in lowered:
        out += " The account that signs in is not allowed to act for that user: add an impersonation rule for it on the server."
    elif "permission_denied" in lowered or "access denied" in lowered or "not authorized" in lowered:
        out += (" The account signed in, but the server's access control refused that user name. It must be a user the server knows, "
                "spelled as it knows it (often the short, lower-case name): try the user name form below, or ask for that user to be allowed to run queries.")
    return out


_HIDDEN_SCHEMAS = {"information_schema", "sys", "pg_catalog", "_impala_builtins"}
_HIDDEN_CATALOGS = {"system", "jmx"}


def choices(kind: str, config: dict, secrets: dict, app_credentials: bool = True, what: str = "schemas") -> dict:
    """The catalogs (Trino) or the schemas / databases a connection form could use, read from the warehouse.

    A failure is a normal result, so the form can fall back to typing the name.
    """
    engine = None
    try:
        user = do_as_user_for({"kind": kind, "config": config})
        engine = build_engine(kind, config, secrets, do_as_user=user, app_credentials=app_credentials)
        if what == "catalogs":
            if kind != "trino":
                return {"ok": True, "names": []}
            sql, hidden = "SHOW CATALOGS", _HIDDEN_CATALOGS
        elif kind == "trino":
            if not config.get("catalog"):
                return {"ok": False, "names": [], "detail": "Choose a catalog first."}
            sql, hidden = f"SHOW SCHEMAS FROM {dialects.quote(config['catalog'], 'trino')}", _HIDDEN_SCHEMAS
        elif kind == "impala":
            sql, hidden = "SHOW DATABASES", _HIDDEN_SCHEMAS
        else:
            sql, hidden = "SELECT schema_name FROM information_schema.schemata", _HIDDEN_SCHEMAS
        future = _pool.submit(lambda: [str(row[0]) for row in _rows(engine, sql)])
        names = future.result(timeout=30)
        return {"ok": True, "names": sorted({name for name in names if name.lower() not in hidden}, key=str.lower)}
    except FutureTimeout:
        return {"ok": False, "names": [], "detail": "No answer within 30 seconds."}
    except Exception as exc:
        return {"ok": False, "names": [], "detail": _redact(_clean_error(exc), secrets)}
    finally:
        if engine is not None:
            engine.dispose()


def _redact(text: str, secrets: dict) -> str:
    for value in list(secrets.values()) + [os.environ.get("CDW_PASSWORD", ""), os.environ.get("CDW_JWT", "")]:
        if value:
            text = text.replace(value, "***")
    return text


def _scalar(engine: Engine, sql: str):
    with engine.connect() as conn:
        return conn.exec_driver_sql(sql).fetchone()


# --- discovery -------------------------------------------------------------------------------

def _rows(engine: Engine, sql: str) -> list[tuple]:
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.exec_driver_sql(sql).fetchall()]
    except Exception as exc:
        raise BadRequest(f"The warehouse rejected the request: {_clean_error(exc)}") from exc


def list_schemas(source: dict) -> list[str]:
    engine, kind, config = engine_for(source), source["kind"], source["config"] or {}
    if kind == "impala":
        names = [str(row[0]) for row in _rows(engine, "SHOW DATABASES")]
    elif kind == "trino":
        names = [str(row[0]) for row in _rows(engine, f"SHOW SCHEMAS FROM {dialects.quote(config['catalog'], 'trino')}")]
    else:
        names = [str(row[0]) for row in _rows(engine, "SELECT schema_name FROM information_schema.schemata")]
    hidden = {"information_schema", "sys", "pg_catalog", "_impala_builtins"}
    return sorted(name for name in names if name.lower() not in hidden)


def list_tables(source: dict, schema: str) -> list[str]:
    engine, kind, config = engine_for(source), source["kind"], source["config"] or {}
    if not dialects.safe_identifier(schema):
        raise BadRequest(f"{schema!r} is not a plain schema name.")
    if kind == "impala":
        sql = f"SHOW TABLES IN {dialects.quote(schema, 'impala')}"
        return sorted(str(row[0]) for row in _rows(engine, sql))
    if kind == "trino":
        sql = f"SHOW TABLES FROM {dialects.qualified('trino', config['catalog'], schema)}"
        return sorted(str(row[0]) for row in _rows(engine, sql))
    rows = _rows(engine, f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{schema}' ORDER BY 1")
    return [str(row[0]) for row in rows]


def describe_table(source: dict, schema: str, table: str) -> list[dict]:
    """[{name, type, comment}] for one table."""
    engine, kind, config = engine_for(source), source["kind"], source["config"] or {}
    for part in (schema, table):
        if not dialects.safe_identifier(part):
            raise BadRequest(f"{part!r} is not a plain name.")
    if kind == "impala":
        rows = _rows(engine, f"DESCRIBE {dialects.qualified('impala', schema, table)}")
        return [{"name": str(r[0]), "type": str(r[1]), "comment": str(r[2] or "") if len(r) > 2 else ""} for r in rows]
    if kind == "trino":
        rows = _rows(engine, f"SHOW COLUMNS FROM {dialects.qualified('trino', config['catalog'], schema, table)}")
        return [{"name": str(r[0]), "type": str(r[1]), "comment": str(r[3] or "") if len(r) > 3 else ""} for r in rows]
    rows = _rows(
        engine,
        "SELECT column_name, data_type FROM information_schema.columns "
        f"WHERE table_schema = '{schema}' AND table_name = '{table}' ORDER BY ordinal_position",
    )
    return [{"name": str(r[0]), "type": str(r[1]), "comment": ""} for r in rows]


def qualified_name(source: dict, schema: str, table: str) -> str:
    """The name to use in SQL, with the quoting of the source's dialect."""
    kind, config, dialect = source["kind"], source["config"] or {}, source["dialect"]
    if kind == "trino":
        return dialects.qualified(dialect, config["catalog"], schema, table)
    return dialects.qualified(dialect, schema, table)
