"""One question, one JSON answer. For jobs outside the chat, such as reading a timetable or writing a draft."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Type

from google.genai import types
from pydantic import BaseModel

from rams.ai.chat import DEFAULT_MODEL, RECOMMENDED_MODELS, RETRYABLE_CODES, get_gemini_client
from rams.ai.nvidia import generate_nvidia_response


class UnreadableReply(ValueError):
    """The reply was not JSON. Asking again usually helps."""


def ask_json(parts: List[types.Part], system: str, schema: Type[BaseModel], shape: str, provider: str, model: Optional[str],
             api_key: str, temperature: float = 0) -> str:
    """The raw reply. Gemini is held to the schema; NVIDIA takes text only and is shown the shape."""
    if provider == "nvidia":
        return generate_nvidia_response(
            [{"role": "user", "content": "\n".join(p.text or "" for p in parts)}], model=model, api_key=api_key, enable_tools=False,
            think=False, system_instruction=f"{system}\nReply with only JSON of this shape: {shape}")["text"]
    client = get_gemini_client(api_key)
    config = types.GenerateContentConfig(system_instruction=system, temperature=temperature, response_mime_type="application/json", response_schema=schema)
    first = model or DEFAULT_MODEL
    names = [first] + [m for m in RECOMMENDED_MODELS if m != first][:2]
    for name in names:
        try:
            answer = client.models.generate_content(model=name, contents=[types.Content(role="user", parts=parts)], config=config)
            return "".join(p.text for p in answer.candidates[0].content.parts if p.text and not p.thought) or "{}"
        except Exception as exc:
            if getattr(exc, "code", None) not in RETRYABLE_CODES or name == names[-1]:
                raise ValueError(f"The AI could not answer ({exc}).") from exc
    return "{}"


def parse_json(raw: str) -> Dict[str, Any]:
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S)
    match = re.search(r"\{.*\}", raw, re.S)
    try:
        # strict=False: models often put real line breaks inside a string.
        answer = json.loads(match.group(0), strict=False) if match else {}
    except json.JSONDecodeError as exc:
        raise UnreadableReply("The AI's reply could not be read. Try again.") from exc
    return answer if isinstance(answer, dict) else {}
