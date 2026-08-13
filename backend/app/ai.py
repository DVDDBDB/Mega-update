"""Small JSON-only helper around the Emergent LLM key (Gemini)."""
import json
import os
import re
import uuid

from emergentintegrations.llm.chat import LlmChat, UserMessage

MODEL = ("gemini", "gemini-3-flash-preview")


def _parse(text: str):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.MULTILINE).strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no json in reply")
    return json.loads(t[start:end + 1])


async def ask_json(system: str, prompt: str, session: str = "") -> dict:
    """Returns the model's JSON object, or {} when AI is unavailable."""
    key = os.environ.get("EMERGENT_LLM_KEY")
    if not key:
        return {}
    try:
        chat = LlmChat(api_key=key, session_id=session or str(uuid.uuid4()),
                       system_message=system).with_model(*MODEL)
        reply = await chat.send_message(UserMessage(text=prompt))
        return _parse(reply if isinstance(reply, str) else str(reply))
    except Exception:
        return {}
