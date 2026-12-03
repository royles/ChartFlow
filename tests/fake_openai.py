"""A tiny OpenAI-compatible chat server that plays the analyst, the explainer and the judge."""

import json
import re

from fastapi import FastAPI, Request

app = FastAPI()
calls: list[dict] = []
judge_reply: dict = {}

MONTHLY = "SELECT date_trunc('month', order_date) AS month, SUM(revenue) AS revenue FROM orders GROUP BY 1 ORDER BY 1"
BY_REGION = (
    "SELECT s.region AS region, SUM(o.revenue) AS revenue FROM orders o JOIN stores s ON o.store_id = s.store_id "
    "GROUP BY 1 ORDER BY 2 DESC"
)
BROKEN = "SELECT date_trunc('month', order_date) AS month, SUM(sales) AS revenue FROM orders GROUP BY 1"
ESCAPE = "SELECT * FROM information_schema.tables"

JUDGE = {
    "sql": {"score": 4, "answers_question": True, "issues": ["Could filter cancelled orders."], "suggested_sql": None},
    "chart": {"score": 5, "appropriate_type": True, "meaningful": True, "issues": [], "suggested_type": None},
    "narrative": {"supported": True, "issues": []},
    "summary": "Answers the question with a suitable chart.",
}


def _question(prompt: str) -> str:
    found = re.search(r"^Question: (.*)$", prompt, flags=re.MULTILINE)
    return found.group(1) if found else ""


def _analyst(prompt: str) -> str:
    question = _question(prompt)
    if "region" in question:
        sql = BY_REGION
    elif "unsafe" in question:
        sql = ESCAPE
    else:
        sql = MONTHLY
    if "broken" in question:
        sql = MONTHLY if "the final query failed" in prompt else BROKEN
    elif "Step 1 action" not in prompt and "explore" in question:
        return json.dumps({"action": "sql", "purpose": "see channels", "sql": "SELECT DISTINCT channel FROM orders"})
    return json.dumps({"action": "final", "sql": sql, "chart": {"type": "auto", "title": "Revenue"}, "assumptions": ["All channels"]})


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    prompt = body["messages"][0]["content"]
    calls.append({"body": body, "prompt": prompt})
    if "careful data analyst" in prompt:
        text = _analyst(prompt)
    elif "start exploring" in prompt:
        text = json.dumps({"questions": [
            "How has revenue changed over time?", "Which sales regions bring in the most money?",
            "Show order_date by store_region", "Compare sales by product group and sales channel",
        ]})
    elif "explaining a chart" in prompt:
        text = json.dumps({"narrative": "Revenue is shown for the period.", "title": "Revenue over time"})
    elif "strict reviewer" in prompt:
        text = json.dumps(judge_reply or JUDGE)
    else:
        text = "ready"
    return {
        "id": "chatcmpl-fake", "object": "chat.completion", "created": 0, "model": body["model"],
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
