"""Infer a data source's schema model from its table and column names: how tables link, and which are bronze, silver or gold.

Nothing here reads data from the warehouse. It works on the catalog (table names, column names and types, a few sample
values), so it is a set of well-labelled guesses, each with the reasons behind it. People can confirm or reject a link and
set a layer by hand; those choices are kept when the model is inferred again. The result is stored with the data source
(`data_sources.schema_model`) so the chat, agents and the Tables page all read the same model.
"""

import re
from datetime import datetime, timezone

from backend import coltypes

LAYERS = ("bronze", "silver", "gold")
_LAYER_ORDER = {name: index for index, name in enumerate(LAYERS)}

_SCHEMA_WORDS = {
    "bronze": {"bronze", "raw", "landing", "land", "staging", "stage", "stg", "ingest", "ingestion", "ingested", "source", "sources", "src", "l0", "l1", "lake", "rawdata"},
    "silver": {"silver", "clean", "cleaned", "cleansed", "curated", "refined", "conformed", "core", "intermediate", "int", "enriched", "standardized", "standardised", "trusted", "validated", "l2"},
    "gold": {"gold", "mart", "marts", "analytics", "reporting", "report", "reports", "presentation", "consumption", "serving", "semantic", "bi", "kpi", "kpis", "l3", "datamart"},
}
_TABLE_WORDS = {
    "bronze": {"raw", "stg", "staging", "src", "landing", "ingest", "ingested", "bronze"},
    "silver": {"clean", "cleaned", "cleansed", "curated", "silver", "int", "intermediate", "enriched", "conformed"},
    "gold": {"gold", "mart", "agg", "aggregate", "aggregated", "aggregates", "summary", "summaries", "rollup", "rollups", "kpi", "kpis", "report", "reporting", "metrics", "daily", "weekly", "monthly", "yearly"},
}
_STAR_WORDS = {"dim", "dimension", "fact", "fct", "facts"}
_PREFIXES = {"dim", "fact", "fct", "stg", "raw", "src", "int", "gold", "silver", "bronze", "clean", "dw", "mart", "agg", "tbl", "vw"}

_BRONZE_COLUMNS = re.compile(
    r"^(_?(ingest(ed|ion)?|load(ed)?|etl|extract(ed)?|batch|source_file|file_?name|record_?hash|rescued|airbyte|fivetran|dlt|kafka|_metadata|raw_).*|.*_(ingested|loaded|extracted)_(at|ts|time|date)|"
    r"_?(ingest|load)_(ts|time|date|id)|_?source_(file|system|filename)|_?(sys|system)_loaded.*)$", re.I)
_SILVER_COLUMNS = re.compile(r"^(_?valid_(from|to)|_?is_(current|deleted|active)|_?effective_(from|to|date)|_?(row_)?version|_?dedup.*|_?scd.*|_?(inserted|updated|modified)_(at|ts|on))$", re.I)
_GOLD_COLUMNS = re.compile(r"^((total|avg|average|sum|num|count|pct|percent|median|min|max|cum|cumulative|ytd|mtd|rolling)_.+|.+_(total|avg|average|sum|count|pct|percent|rate|ratio|ytd|mtd|share|growth|index|score))$", re.I)

_KEY_SUFFIXES = ("id", "key", "code", "sk", "uuid", "pk")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def label(table: dict) -> str:
    return f"{table['schema']}.{table['table']}" if table.get("schema") else table["table"]


def _words(text: str) -> list[str]:
    return [word for word in re.split(r"[^a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", str(text or "")).lower()) if word]


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ses", "xes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def stem(table_name: str) -> str:
    """The thing a table is about: `dim_customers` and `stg_customer` are both `customer`."""
    words = _words(table_name)
    while len(words) > 1 and words[0] in _PREFIXES:
        words = words[1:]
    while len(words) > 1 and words[-1] in _PREFIXES | {"v", "view", "table", "tbl", "dim", "fact", "daily", "weekly", "monthly", "history", "hist"}:
        words = words[:-1]
    return "_".join(words[:-1] + [_singular(words[-1])]) if words else ""


def _column_stem(name: str) -> tuple[str, str]:
    """('customer', 'id') for customer_id, ('', '') for a name that does not end like a key."""
    words = _words(name)
    if len(words) >= 2 and words[-1] in _KEY_SUFFIXES:
        return "_".join(words[:-1][:-1] + [_singular(words[-2])]), words[-1]
    if len(words) == 1:
        for suffix in sorted(_KEY_SUFFIXES, key=len, reverse=True):
            if words[0].endswith(suffix) and len(words[0]) > len(suffix) + 2:
                return _singular(words[0][: -len(suffix)]), suffix
    return "", ""


def key_column(table: dict) -> str | None:
    """The column that looks like the table's own key: `id`, `<thing>_id`, `<thing>_key`..."""
    names = {column["name"].lower(): column["name"] for column in table["columns"]}
    thing = stem(table["table"])
    candidates = ["id", "pk", "uuid"]
    for suffix in _KEY_SUFFIXES:
        candidates += [f"{thing}_{suffix}", f"{thing}{suffix}"]
    for name in candidates:
        if name in names:
            return names[name]
    return None


def _kind(column: dict) -> str:
    return column.get("kind") or coltypes.kind_of(column.get("type"))


def _values(table: dict, column: str) -> set:
    return {str(row.get(column)) for row in table.get("sample") or [] if row.get(column) is not None}


def relationship_id(source: str, column: str, target: str, target_column: str) -> str:
    return f"{source}.{column}->{target}.{target_column}".lower()


def _links(tables: list[dict]) -> list[dict]:
    keys = {label(t): key_column(t) for t in tables}
    stems = {label(t): stem(t["table"]) for t in tables}
    found: dict[str, dict] = {}

    def add(a: dict, column: dict, b: dict, target: dict, kind: str, score: float, reason: str):
        rid = relationship_id(label(a), column["name"], label(b), target["name"])
        samples = _values(a, column["name"]) & _values(b, target["name"])
        if samples:
            score, reason = min(0.98, score + 0.05), reason + f"; sample values such as {sorted(samples)[0]} appear in both"
        current = found.get(rid)
        if current is None or score > current["confidence"]:
            found[rid] = {"id": rid, "from": label(a), "from_column": column["name"], "to": label(b), "to_column": target["name"],
                          "kind": kind, "confidence": round(score, 2), "reasons": [reason], "status": "inferred"}

    for a in tables:
        own_key = keys[label(a)]
        for column in a["columns"]:
            name = column["name"]
            lowered = name.lower()
            thing, suffix = _column_stem(name)
            for b in tables:
                if a is b:
                    continue
                key = keys[label(b)]
                target = next((c for c in b["columns"] if c["name"] == key), None) if key else None
                if target is None:
                    continue
                same_name = lowered == key.lower()
                # The same key in two stages of the pipeline may be typed differently (text when raw, a number once cleaned).
                if not coltypes.compatible(_kind(column), _kind(target)) and not (same_name and name == own_key):
                    continue
                if same_name and name != own_key and key.lower() != "id":
                    add(a, column, b, target, "many-to-one", 0.9, f"{label(a)}.{name} has the same name as the key of {label(b)}")
                elif same_name and name == own_key and key.lower() != "id":
                    if label(a) > label(b):
                        continue
                    add(a, column, b, target, "one-to-one", 0.55, f"{label(a)} and {label(b)} share the key {name}, so they may describe the same thing at different stages")
                elif thing and thing == stems[label(b)] and key.lower() == "id" and name != own_key:
                    add(a, column, b, target, "many-to-one", 0.8, f"{name} names {label(b)} and that table's key is id")
                elif thing and thing != stems[label(a)] and thing.endswith("_" + stems[label(b)]) and name != own_key and key.lower() in ("id", f"{stems[label(b)]}_{suffix}"):
                    add(a, column, b, target, "many-to-one", 0.7, f"{name} looks like a {stems[label(b)]} reference (a role such as billing or ship-to)")
    # Columns that share a key-like name where neither table owns the key.
    by_name: dict[str, list[tuple[dict, dict]]] = {}
    for table in tables:
        for column in table["columns"]:
            if _column_stem(column["name"])[1] and column["name"] != keys[label(table)]:
                by_name.setdefault(column["name"].lower(), []).append((table, column))
    for name, holders in by_name.items():
        if len(holders) < 2 or any(name == (keys[label(t)] or "").lower() for t in tables):
            continue
        for index, (a, column) in enumerate(holders):
            for b, other in holders[index + 1:]:
                if coltypes.compatible(_kind(column), _kind(other)):
                    add(a, column, b, other, "shared", 0.45, f"{label(a)} and {label(b)} both have {column['name']}, and neither owns it as a key")
    # A column that already has a stronger link is not also offered as a weak guess.
    strong = {(r["from"], r["from_column"]) for r in found.values() if r["kind"] != "shared"}
    out = [r for r in found.values() if r["kind"] != "shared" or (r["from"], r["from_column"]) not in strong]
    # One column should point at one table: keep the best, unless they are close (a genuinely ambiguous key).
    best: dict[tuple, float] = {}
    for r in out:
        best[(r["from"], r["from_column"])] = max(best.get((r["from"], r["from_column"]), 0), r["confidence"])
    out = [r for r in out if r["confidence"] >= best[(r["from"], r["from_column"])] - 0.15 and r["confidence"] >= 0.4]
    return sorted(out, key=lambda r: (-r["confidence"], r["from"], r["from_column"]))


def _hits(words: list[str], vocabulary: dict[str, set]) -> dict[str, str]:
    out = {}
    for layer, names in vocabulary.items():
        match = next((word for word in words if word in names), None)
        if match:
            out[layer] = match
    return out


def _layer_evidence(table: dict) -> dict[str, list[tuple[float, str]]]:
    evidence: dict[str, list[tuple[float, str]]] = {layer: [] for layer in LAYERS}
    for layer, word in _hits(_words(table.get("schema") or ""), _SCHEMA_WORDS).items():
        evidence[layer].append((2.0, f"the schema name has “{word}”"))
    for layer, word in _hits(_words(table["table"]), _TABLE_WORDS).items():
        evidence[layer].append((1.5, f"the table name has “{word}”"))
    if any(word in _STAR_WORDS for word in _words(table["table"])):
        evidence["gold"].append((1.0, "the table name marks a dimension or fact table"))
    names = [column["name"] for column in table["columns"]]
    bronze = [n for n in names if _BRONZE_COLUMNS.match(n)]
    if bronze:
        evidence["bronze"].append((2.0 if len(bronze) > 1 else 1.5, f"it has load or ingestion columns ({', '.join(bronze[:3])})"))
    kinds = [_kind(column) for column in table["columns"]]
    if len(kinds) >= 6 and kinds.count("text") / len(kinds) >= 0.9 and any(re.search(r"(date|amount|price|qty|quantity|count|total|_ts)", n, re.I) for n in names):
        evidence["bronze"].append((1.0, "every column is text, even those named like dates or amounts: the data has not been typed yet"))
    silver = [n for n in names if _SILVER_COLUMNS.match(n)]
    if silver:
        evidence["silver"].append((1.0, f"it tracks row history or deduplication ({', '.join(silver[:3])})"))
    gold = [n for n in names if _GOLD_COLUMNS.match(n)]
    if len(gold) >= 2:
        evidence["gold"].append((1.5, f"it holds computed measures ({', '.join(gold[:3])})"))
    return evidence


def _roles(tables: list[dict], links: list[dict]) -> dict[str, tuple[str, list[str]]]:
    live = [r for r in links if r["kind"] == "many-to-one" and r["confidence"] >= 0.6]
    out_count: dict[str, int] = {}
    in_count: dict[str, int] = {}
    for r in live:
        out_count[r["from"]] = out_count.get(r["from"], 0) + 1
        in_count[r["to"]] = in_count.get(r["to"], 0) + 1
    roles = {}
    for table in tables:
        name = label(table)
        words = _words(table["table"])
        measures = [c for c in table["columns"] if _kind(c) == "numeric" and not _column_stem(c["name"])[1]]
        dated = any(_kind(c) == "temporal" for c in table["columns"])
        if out_count.get(name, 0) >= 2 and measures:
            roles[name] = ("fact", [f"it points at {out_count[name]} other tables and holds measures such as {measures[0]['name']}"])
        elif out_count.get(name, 0) >= 1 and measures and dated and not any(word in ("dim", "dimension") for word in words):
            roles[name] = ("fact", [f"it records dated events with measures such as {measures[0]['name']} and points at another table"])
        elif any(word in ("fact", "fct", "facts") for word in words):
            roles[name] = ("fact", ["the table name says fact"])
        elif any(word in ("dim", "dimension") for word in words):
            roles[name] = ("dimension", ["the table name says dimension"])
        elif in_count.get(name, 0) >= 1 and out_count.get(name, 0) <= 1:
            roles[name] = ("dimension", [f"{in_count[name]} other table{'s' if in_count[name] > 1 else ''} point at it and it points at few or none"])
    return roles


def _layers(tables: list[dict]) -> dict[str, dict]:
    result = {}
    for table in tables:
        evidence = _layer_evidence(table)
        scores = {layer: sum(weight for weight, _ in items) for layer, items in evidence.items()}
        layer = max(LAYERS, key=lambda name: (scores[name], -_LAYER_ORDER[name]))
        if scores[layer] < 1.0:
            result[label(table)] = {"layer": None, "layer_confidence": None, "layer_reasons": []}
            continue
        rivals = sorted((s for name, s in scores.items() if name != layer), reverse=True)[0]
        confidence = "high" if scores[layer] >= 3 and scores[layer] - rivals >= 1.5 else "medium" if scores[layer] >= 1.5 and scores[layer] - rivals >= 1 else "low"
        result[label(table)] = {"layer": layer, "layer_confidence": confidence, "layer_reasons": [text[0].upper() + text[1:] for _, text in evidence[layer]]}
    # A schema whose tables mostly look like one layer lends that layer to its undecided tables.
    by_schema: dict[str, list[dict]] = {}
    for table in tables:
        by_schema.setdefault(table.get("schema") or "", []).append(table)
    for schema, members in by_schema.items():
        decided = [result[label(t)]["layer"] for t in members if result[label(t)]["layer"]]
        if len(members) < 2 or not decided:
            continue
        top = max(set(decided), key=decided.count)
        if decided.count(top) / len(members) >= 0.6:
            for table in members:
                if not result[label(table)]["layer"]:
                    result[label(table)] = {"layer": top, "layer_confidence": "low",
                                            "layer_reasons": [f"{decided.count(top)} of the {len(members)} tables in schema {schema or '(default)'} look like {top}"]}
    return result


def _lineage(tables: list[dict], layers: dict[str, dict]) -> dict[str, list[str]]:
    """For each table with a layer, the tables of the layer below that are about the same thing."""
    by_stem: dict[str, list[dict]] = {}
    for table in tables:
        by_stem.setdefault(stem(table["table"]), []).append(table)
    out: dict[str, list[str]] = {}
    for table in tables:
        mine = layers[label(table)]["layer"]
        if not mine or _LAYER_ORDER[mine] == 0:
            continue
        below = [other for other in by_stem.get(stem(table["table"]), [])
                 if other is not table and layers[label(other)]["layer"] and _LAYER_ORDER[layers[label(other)]["layer"]] < _LAYER_ORDER[mine]]
        if below:
            nearest = max(_LAYER_ORDER[layers[label(other)]["layer"]] for other in below)
            out[label(table)] = sorted(label(other) for other in below if _LAYER_ORDER[layers[label(other)]["layer"]] == nearest)
    return out


def infer(tables: list[dict], previous: dict | None = None) -> dict:
    """The schema model for these tables. Choices people made in `previous` (link status, layer set by hand) are kept."""
    previous = previous or {}
    for table in tables:
        for column in table["columns"]:
            column.setdefault("kind", coltypes.kind_of(column.get("type")))
    links = _links(tables)
    decided = {r["id"]: r for r in previous.get("relationships") or []}
    for link in links:
        old = decided.get(link["id"])
        if old and old.get("status") in ("confirmed", "rejected"):
            link["status"] = old["status"]
    for rid, old in decided.items():
        if old.get("status") == "manual" and all(link["id"] != rid for link in links):
            if any(label(t) == old["from"] for t in tables) and any(label(t) == old["to"] for t in tables):
                links.append(old)
    layers = _layers(tables)
    roles = _roles(tables, [r for r in links if r["status"] != "rejected"])
    lineage = _lineage(tables, layers)
    entries = {}
    for table in tables:
        name = label(table)
        entry = {**layers[name], "role": None, "role_reasons": [], "sources": lineage.get(name, []), "layer_set": "auto"}
        if name in roles:
            entry["role"], entry["role_reasons"] = roles[name][0], roles[name][1]
        old = (previous.get("tables") or {}).get(name) or {}
        if old.get("layer_set") in (*LAYERS, "none"):
            entry["layer_set"] = old["layer_set"]
        entries[name] = entry
    return {"version": 1, "inferred_at": _now(), "relationships": links, "tables": entries}


def effective_layer(entry: dict | None) -> str | None:
    """The layer to show: the one set by hand, or the inferred one."""
    if not entry:
        return None
    setting = entry.get("layer_set") or "auto"
    if setting == "none":
        return None
    return setting if setting in LAYERS else entry.get("layer")


def live_links(model: dict | None, names: set[str] | None = None) -> list[dict]:
    """Links that have not been rejected, optionally only between the named tables."""
    return [r for r in (model or {}).get("relationships") or []
            if r["status"] != "rejected" and (names is None or (r["from"] in names and r["to"] in names))]


def summary(model: dict | None) -> dict:
    model = model or {}
    entries = model.get("tables") or {}
    counts = {layer: 0 for layer in LAYERS}
    for entry in entries.values():
        layer = effective_layer(entry)
        if layer:
            counts[layer] += 1
    links = live_links(model)
    return {
        "tables": len(entries), "layers": counts, "unlayered": len(entries) - sum(counts.values()),
        "links": len(links), "confirmed": sum(1 for r in links if r["status"] in ("confirmed", "manual")),
        "facts": sum(1 for e in entries.values() if e.get("role") == "fact"),
        "dimensions": sum(1 for e in entries.values() if e.get("role") == "dimension"),
    }
