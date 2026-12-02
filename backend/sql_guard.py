"""Only let read-only SQL over the data source's own tables reach the warehouse.

The SQL is parsed in the data source's dialect. It must be exactly one SELECT
(or WITH ... SELECT, or a UNION of them), may only read tables that are in the
catalog and switched on, and may not call table functions that read files or
other systems. A row limit is added when there is none.

This is a second line of defence. Connect the app with a warehouse account that
has read-only access to the schemas it should chart.
"""

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, SqlglotError

from backend import dialects
from backend.errors import BadRequest

_FORBIDDEN = tuple(
    getattr(exp, name)
    for name in (
        "Insert", "Update", "Delete", "Drop", "Create", "Alter", "Merge", "Command", "Use", "TruncateTable",
        "Copy", "Grant", "Revoke", "Set", "Commit", "Rollback", "Transaction", "Attach", "Detach", "LoadData",
        "Pragma", "AlterTable",
    )
    if hasattr(exp, name)
)


@dataclass
class Checked:
    sql: str
    tables: list[tuple[str, str]] = field(default_factory=list)
    limited: bool = False


def check(sql: str, dialect: str, allowed: list[dict], default_schema: str, catalog: str, max_rows: int) -> Checked:
    """Validate `sql` and return what to run.

    allowed: the data source's switched-on tables, each {"schema_name", "table_name"}.
    default_schema: the schema an unqualified table name belongs to.
    """
    text = str(sql or "").strip()
    if not text:
        raise BadRequest("Write a SQL query first.")
    read = dialects.get(dialect)["sqlglot"]
    try:
        statements = [item for item in sqlglot.parse(text, read=read) if item is not None]
    except (ParseError, SqlglotError) as exc:
        raise BadRequest(f"That SQL could not be parsed as {dialects.get(dialect)['label']}: {_short(exc)}") from exc
    if len(statements) != 1:
        raise BadRequest("Run one SELECT statement at a time.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Subquery)):
        raise BadRequest("Only SELECT queries are allowed.")
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN):
            raise BadRequest("Only read-only SELECT queries are allowed.")
        if isinstance(node, exp.Select) and node.args.get("into"):
            raise BadRequest("SELECT ... INTO is not allowed.")

    by_name: dict[str, list[str]] = {}
    pairs = set()
    for item in allowed:
        schema, table = str(item["schema_name"]).lower(), str(item["table_name"]).lower()
        pairs.add((schema, table))
        by_name.setdefault(table, []).append(schema)

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    used: list[tuple[str, str]] = []
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise BadRequest("Table functions are not allowed. Query tables from the catalog.")
        name = table.name.lower()
        schema = (table.args["db"].name if table.args.get("db") else "").lower()
        cat = (table.args["catalog"].name if table.args.get("catalog") else "").lower()
        if not schema and name in cte_names:
            continue
        if cat and catalog and cat != catalog.lower():
            raise BadRequest(f"The catalog {table.args['catalog'].name!r} is not part of this data source.")
        if not schema:
            candidates = by_name.get(name, [])
            if default_schema.lower() in candidates:
                schema = default_schema.lower()
            elif len(candidates) == 1:
                schema = candidates[0]
            elif len(candidates) > 1:
                raise BadRequest(f"The table {table.name!r} exists in several schemas. Qualify it as schema.{table.name}.")
        if (schema, name) not in pairs:
            where = f"{schema}.{name}" if schema else name
            raise BadRequest(
                f"The table {where!r} is not available. Use only tables listed for this data source and switched on."
            )
        used.append((schema, name))

    final = text.rstrip().rstrip(";").rstrip()
    limited = False
    limit = tree.args.get("limit")
    if limit is None:
        limited = True
        if "--" in final or "/*" in final:
            final = tree.limit(max_rows, copy=True).sql(dialect=read)
        else:
            final = f"{final}\nLIMIT {max_rows}"
    return Checked(sql=final, tables=sorted(set(used)), limited=limited)


def _short(exc: Exception) -> str:
    return str(exc).splitlines()[0][:240]
