"""Try a model setting with a small real request, before or after saving it."""

import time

from backend import model_settings, models
from backend.errors import BadRequest

_SKIPPED = {
    "llm": "No LLM: the chat uses the data finder and an automatic chart. External agents can still use the MCP tools.",
    "judge": "No judge: answers are not reviewed automatically.",
}


def run(role: str, draft: dict) -> dict:
    """Test one role using the saved settings with `draft` applied on top.

    A failed provider call is a normal result (ok: false), not an HTTP error.
    Only settings that could never be valid raise BadRequest.
    """
    if role not in model_settings.ROLES:
        raise BadRequest(f"role must be one of: {', '.join(model_settings.ROLES)}.")
    cfg = model_settings.apply_update(model_settings.load(), draft or {})
    section = cfg[role]
    result = {"role": role, "provider": section["provider"], "model": section["model"]}
    if section["provider"] == "none" or (section["provider"] == "same" and cfg["llm"]["provider"] == "none"):
        result.update(ok=True, skipped=True, latency_ms=0, detail=_SKIPPED[role])
        return result
    started = time.monotonic()
    try:
        reply = models.generate(cfg, "Reply with the single word: ready", role)
        ok, detail = True, f"The model replied: {reply[:120]}"
    except Exception as exc:  # providers raise BadRequest; SDKs can raise anything else
        ok = False
        message = str(exc) if isinstance(exc, BadRequest) else f"{type(exc).__name__}: {exc}"
        detail = model_settings.redact(message, cfg)
    result.update(ok=ok, skipped=False, detail=detail, latency_ms=int((time.monotonic() - started) * 1000))
    return result
