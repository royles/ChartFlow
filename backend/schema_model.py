"""The inferred schema model of a data source, kept with the data source so every reader sees the same one.

`catalog.refresh` rebuilds it after reading the warehouse. People can confirm or reject links and set a layer by hand;
those choices survive a rebuild. The Tables page, the chat's prompts and the MCP `describe_data_source` tool all read it.
"""

from backend import catalog, db, schema_infer
from backend.errors import BadRequest, NotFound


def _tables(source_id: str) -> list[dict]:
    return [catalog.public_table(row) for row in catalog.tables_of(source_id)]


def rebuild(source_id: str) -> dict:
    """Infer again from the stored catalog and save it, keeping what people decided."""
    row = db.one("SELECT schema_model FROM data_sources WHERE id = ?", (source_id,)) or {}
    model = schema_infer.infer(_tables(source_id), row.get("schema_model"))
    db.update("data_sources", source_id, {"schema_model": model})
    return model


def get(source_id: str) -> dict:
    row = db.one("SELECT schema_model FROM data_sources WHERE id = ?", (source_id,)) or {}
    model = row.get("schema_model")
    return model if model else (rebuild(source_id) if catalog.tables_of(source_id) else {"version": 1, "relationships": [], "tables": {}})


def view(source_id: str) -> dict:
    """The model as the page needs it: per table by id, with the layer to show."""
    model = get(source_id)
    rows = {f"{r['schema_name']}.{r['table_name']}" if r["schema_name"] else r["table_name"]: r for r in catalog.tables_of(source_id)}
    tables = {}
    for name, entry in (model.get("tables") or {}).items():
        row = rows.get(name)
        if row is None:
            continue
        public = catalog.public_table(row, with_sample=False)
        tables[row["id"]] = {
            "name": name, "layer": schema_infer.effective_layer(entry), "inferred_layer": entry.get("layer"), "layer_set": entry.get("layer_set", "auto"),
            "confidence": entry.get("layer_confidence"), "reasons": entry.get("layer_reasons") or [], "role": entry.get("role"),
            "role_reasons": entry.get("role_reasons") or [], "sources": entry.get("sources") or [], "key_column": schema_infer.key_column(public),
        }
    ids = {entry["name"]: table_id for table_id, entry in tables.items()}
    links = [{**r, "from_id": ids.get(r["from"]), "to_id": ids.get(r["to"])} for r in model.get("relationships") or [] if r["from"] in ids and r["to"] in ids]
    return {"inferred_at": model.get("inferred_at"), "summary": schema_infer.summary(model), "relationships": links, "tables": tables}


def set_link(source_id: str, link_id: str, status: str) -> dict:
    if status not in ("inferred", "confirmed", "rejected"):
        raise BadRequest("status is inferred, confirmed or rejected.")
    model = get(source_id)
    link = next((r for r in model.get("relationships") or [] if r["id"] == link_id), None)
    if link is None:
        raise NotFound("That link is not in the schema model.")
    link["status"] = status
    db.update("data_sources", source_id, {"schema_model": model})
    return view(source_id)


def set_layer(source_id: str, table_id: str, layer: str) -> dict:
    if layer not in ("auto", "none", *schema_infer.LAYERS):
        raise BadRequest("layer is auto, bronze, silver, gold or none.")
    row = catalog.get_table(source_id, table_id)
    name = f"{row['schema_name']}.{row['table_name']}" if row["schema_name"] else row["table_name"]
    model = get(source_id)
    entry = (model.get("tables") or {}).get(name)
    if entry is None:
        raise NotFound("That table is not in the schema model yet. Infer the schema first.")
    entry["layer_set"] = layer
    db.update("data_sources", source_id, {"schema_model": model})
    return view(source_id)


def annotate(tables: list[dict], source_id: str) -> list[dict]:
    """Add layer, role and links to tables (as `catalog.public_table` returns them) for prompts and agents."""
    model = get(source_id)
    entries = model.get("tables") or {}
    names = {f"{t['schema']}.{t['table']}" if t.get("schema") else t["table"] for t in tables}
    links = schema_infer.live_links(model, names)
    for table in tables:
        name = f"{table['schema']}.{table['table']}" if table.get("schema") else table["table"]
        entry = entries.get(name) or {}
        table["layer"] = schema_infer.effective_layer(entry)
        table["role"] = entry.get("role")
        table["links"] = [f"{r['from_column']} -> {r['to']}.{r['to_column']}" + ("" if r["status"] in ("confirmed", "manual") else " (inferred)")
                          for r in links if r["from"] == name]
    return tables


def public_links(source_id: str, names: set[str]) -> list[dict]:
    """Links between the named tables, for agents."""
    return [{"from": f"{r['from']}.{r['from_column']}", "to": f"{r['to']}.{r['to_column']}", "relationship": r["kind"],
             "confidence": r["confidence"], "confirmed": r["status"] in ("confirmed", "manual"), "why": r["reasons"][0] if r["reasons"] else ""}
            for r in schema_infer.live_links(get(source_id), names)]
