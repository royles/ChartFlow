"""Amazon Bedrock chat through the Converse API.

Saved keys are used when present. Otherwise boto3 falls back to its normal
chain: environment variables, then the Cloudera AI runtime role. Blank key
variables are ignored so an empty prototype form does not hide the role.
"""

import os
import threading

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.errors import BadRequest

_PROFILE_PREFIXES = ("us", "eu", "apac", "jp", "au", "ca", "global", "us-gov")
_BLANK_KEYS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")

_clients: dict = {}
_clients_lock = threading.Lock()


def client(service: str, creds: dict):
    for name in _BLANK_KEYS:
        if os.environ.get(name, "").strip() == "":
            os.environ.pop(name, None)
    kwargs = {"region_name": creds["region"]}
    if creds.get("access_key_id"):
        kwargs["aws_access_key_id"] = creds["access_key_id"]
        kwargs["aws_secret_access_key"] = creds["secret_access_key"]
        kwargs["aws_session_token"] = creds.get("session_token")
    key = (service, *sorted((name, str(value)) for name, value in kwargs.items()))
    with _clients_lock:
        if key not in _clients:
            if len(_clients) >= 16:
                _clients.clear()
            config = Config(max_pool_connections=16, retries={"max_attempts": 6, "mode": "adaptive"})
            _clients[key] = boto3.session.Session().client(service, config=config, **kwargs)
        return _clients[key]


def converse(creds: dict, model: str, prompt: str, max_tokens: int = 2000) -> str:
    """Converse works across Claude, Nova, and Llama models."""
    runtime = client("bedrock-runtime", creds)
    try:
        response = runtime.converse(
            modelId=model,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": max_tokens, "temperature": 0.1},
        )
    except (BotoCoreError, ClientError) as exc:
        raise BadRequest(f"Amazon Bedrock rejected the chat request: {exc}{_profile_hint(exc, model)}") from exc
    parts = response.get("output", {}).get("message", {}).get("content", [])
    text = "".join(part.get("text", "") for part in parts).strip()
    if not text:
        raise BadRequest("Amazon Bedrock returned an empty answer.")
    return text


def _profile_hint(exc: Exception, model: str) -> str:
    """Newer models can only be called through an inference profile id, not the bare model id."""
    if "inference profile" not in str(exc) or model.startswith("arn:"):
        return ""
    bare = model.split(".", 1)[1] if model.split(".", 1)[0] in _PROFILE_PREFIXES else model
    return (
        f" This model needs an inference profile id. Add a region prefix, for example "
        f"us.{bare}, eu.{bare} or global.{bare}, or paste the inference profile ARN."
    )
