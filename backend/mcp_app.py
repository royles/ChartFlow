"""The interactive chart that MCP hosts show for render_chart and ask_for_chart (the MCP Apps extension).

The page carries Vega, Vega-Lite and vega-embed inline and its Content-Security-Policy allows no network
requests, so a chart drawn in a host never loads anything from, or sends anything to, another site.
"""

from functools import lru_cache
from pathlib import Path

URI = "ui://chartflow/chart.html"
SCRIPT = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "mcp-app" / "chart-app.js"
CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:"

_STYLE = """
:root { color-scheme: light dark; font: 13px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif; }
html, body { margin: 0; background: transparent; color: #27272a; }
[data-theme="dark"] body { color: #e4e4e7; }
main { padding: 8px 12px 10px; }
.chart { width: 100%; min-height: 80px; }
.chart .vega-embed { width: 100%; }
.notes { margin: 6px 0 0; padding-left: 18px; font-size: 12px; opacity: 0.8; }
.notes:empty { display: none; }
h1 { font-size: 17px; margin: 2px 0 4px; }
h2 { font-size: 14px; margin: 0 0 6px; }
.lede { margin: 0 0 10px; opacity: 0.85; }
.board { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: 12px; }
.tile { grid-column: span 12; border: 1px solid #d4d4d8; border-radius: 8px; padding: 10px 12px; min-width: 0; }
[data-theme="dark"] .tile { border-color: #3f3f46; }
.tile details { font-size: 12px; margin-top: 4px; }
.table-wrap { overflow: auto; max-height: 20rem; }
table { border-collapse: collapse; font-size: 12px; }
th, td { text-align: left; padding: 3px 8px; border-bottom: 1px solid #d4d4d8; white-space: nowrap; }
[data-theme="dark"] th, [data-theme="dark"] td { border-color: #3f3f46; }
.warn { color: #9a3412; font-size: 12px; margin: 0 0 6px; }
[data-theme="dark"] .warn { color: #fdba74; }
@media (min-width: 560px) { .tile.w3, .tile.w4 { grid-column: span 6; } .tile.w6, .tile.w8 { grid-column: span 12; } }
@media (min-width: 860px) { .tile.w3 { grid-column: span 3; } .tile.w4 { grid-column: span 4; } .tile.w6 { grid-column: span 6; } .tile.w8 { grid-column: span 8; } }
"""


@lru_cache(maxsize=1)
def html() -> str | None:
    """The app page, or None when the frontend has not been built."""
    if not SCRIPT.is_file():
        return None
    script = SCRIPT.read_text(encoding="utf-8").replace("</script", "<\\/script")
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"{CSP}\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>ChartFlow chart</title><style>{_STYLE}</style></head>"
        "<body><main id=\"chart\"></main>"
        f"<script>{script}</script></body></html>"
    )
