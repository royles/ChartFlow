"""Call the configured LLM or judge model, whichever provider hosts it."""

from backend import bedrock, model_settings, openai_compat, stopping
from backend.errors import BadRequest


def generate(cfg: dict, prompt: str, role: str = "llm") -> str:
    """Run a prompt on the LLM, or on the judge model when role is "judge". Gives up at once if the question is stopped."""
    return stopping.run(_generate, cfg, prompt, role)


def _generate(cfg: dict, prompt: str, role: str = "llm") -> str:
    role = model_settings.resolve(cfg, role)
    section = cfg[role]
    if section["provider"] == "bedrock":
        return bedrock.converse(model_settings.bedrock_credentials(cfg, role), section["model"], prompt)
    if section["provider"] == "openai":
        return openai_compat.chat(model_settings.openai_credentials(cfg, role), section["model"], prompt)
    if role == "llm":
        raise BadRequest("No LLM is configured. Set one on the Models page, or use the MCP tools from an external LLM.")
    raise BadRequest("No judge model is configured.")
