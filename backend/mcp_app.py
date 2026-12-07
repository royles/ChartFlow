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
#chart { width: 100%; min-height: 120px; }
#chart .vega-embed { width: 100%; }
#notes { margin: 6px 0 0; padding-left: 18px; font-size: 12px; opacity: 0.8; }
#notes:empty { display: none; }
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
        "<body><main><div id=\"chart\" role=\"img\"></div><ul id=\"notes\"></ul></main>"
        f"<script>{script}</script></body></html>"
    )
