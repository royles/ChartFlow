"""OpenAI client API chat through the `openai` SDK.

Any server that speaks the OpenAI API works by setting a base URL: OpenAI,
Azure OpenAI's v1 endpoint, vLLM, Ollama, or Cloudera AI Inference.
"""

from openai import OpenAI, OpenAIError

from backend.errors import BadRequest


def _client(creds: dict) -> OpenAI:
    return OpenAI(api_key=creds["api_key"], base_url=creds["base_url"], timeout=90, max_retries=3)


def chat(creds: dict, model: str, prompt: str) -> str:
    client = _client(creds)
    try:
        response = client.chat.completions.create(
            model=model, messages=[{"role": "user", "content": prompt}], temperature=0.1
        )
    except OpenAIError as exc:
        raise BadRequest(f"The OpenAI endpoint rejected the chat request: {exc}") from exc
    text = (response.choices[0].message.content or "").strip() if response.choices else ""
    if not text:
        raise BadRequest("The OpenAI endpoint returned an empty answer.")
    return text
