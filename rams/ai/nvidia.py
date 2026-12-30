"""Minimal OpenAI-compatible NVIDIA Nemotron client for RAMS.

The client intentionally uses the standard library so the existing Gemini client
remains independent. Tool calls run through ``rams.ai.runtime.execute_model_tool``,
which logs them and holds destructive ones for confirmation.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, Iterator, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from rams import accounts
from rams.ai.runtime import MAX_TOOL_ROUNDS, describe_turn, execute_model_tool, openai_tool_definitions

DEFAULT_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3-nano-30b-a3b"


def nvidia_config(api_key: Optional[str] = None, base_url: Optional[str] = None, model: Optional[str] = None) -> Dict[str, str]:
    key = api_key or accounts.get_secret("NVIDIA_API_KEY")
    endpoint = (base_url or os.getenv("NVIDIA_BASE_URL", DEFAULT_NVIDIA_BASE_URL)).strip().rstrip("/")
    target_model = model or os.getenv("NVIDIA_MODEL", DEFAULT_NVIDIA_MODEL)
    if not key:
        raise ValueError("NVIDIA_API_KEY is not configured.")
    if not endpoint.startswith(("https://", "http://")) or "/v1" not in endpoint:
        raise ValueError("NVIDIA_BASE_URL must be an HTTP(S) OpenAI-compatible /v1 endpoint.")
    if not target_model.strip():
        raise ValueError("NVIDIA_MODEL cannot be empty.")
    return {"api_key": key, "base_url": endpoint, "model": target_model.strip()}


def _open(payload: Dict[str, Any], config: Dict[str, str]):
    request = Request(
        config["base_url"] + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {config['api_key']}", "Content-Type": "application/json",
                 "Accept": "text/event-stream" if payload.get("stream") else "application/json"},
    )
    try:
        return urlopen(request, timeout=60)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"NVIDIA inference HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"NVIDIA inference request failed: {exc}") from exc


def _request(payload: Dict[str, Any], config: Dict[str, str]) -> Dict[str, Any]:
    """The whole reply at once."""
    try:
        with _open(payload, config) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"NVIDIA inference request failed: {exc}") from exc


def _stream_request(payload: Dict[str, Any], config: Dict[str, str]) -> Iterator[Dict[str, Any]]:
    """The reply piece by piece, as OpenAI-style deltas."""
    try:
        with _open({**payload, "stream": True}, config) as response:
            for raw in response:
                line = raw.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                event = json.loads(data)
                if event.get("error"):
                    raise RuntimeError(f"NVIDIA inference failed: {event['error']}")
                for choice in event.get("choices") or []:
                    yield choice.get("delta") or {}
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"NVIDIA inference request failed: {exc}") from exc


def _build_payload(messages: List[Dict[str, str]], model: str, system_instruction: Optional[str], enable_tools: bool) -> Dict[str, Any]:
    conversation: List[Dict[str, Any]] = [{"role": "system", "content": system_instruction}] if system_instruction else []
    conversation += [{"role": m["role"], "content": m.get("content", "")} for m in messages]
    payload: Dict[str, Any] = {"model": model, "messages": conversation, "temperature": 0.2}
    if enable_tools:
        payload["tools"] = openai_tool_definitions()
        payload["tool_choice"] = "auto"
    return payload


def _run_tool_calls(payload: Dict[str, Any], content: Optional[str], tool_calls: List[Dict[str, Any]],
                    turn_log: List[Dict[str, Any]]) -> None:
    """Runs the requested tools and adds the calls and results to the conversation."""
    payload["messages"].append({"role": "assistant", "content": content, "tool_calls": tool_calls})
    for call in tool_calls:
        function = call.get("function") or {}
        name = function.get("name", "")
        try:
            result = execute_model_tool(name, json.loads(function.get("arguments") or "{}"), turn_log)
        except json.JSONDecodeError:
            result = {"success": False, "error": "Arguments were not valid JSON; nothing was run."}
        payload["messages"].append({"role": "tool", "tool_call_id": call.get("id") or name, "name": name,
                                    "content": json.dumps(result, default=str)})


def generate_nvidia_response(
    messages: List[Dict[str, str]], model: Optional[str] = None, api_key: Optional[str] = None,
    system_instruction: Optional[str] = None, enable_tools: bool = True, base_url: Optional[str] = None,
    max_tool_rounds: int = MAX_TOOL_ROUNDS, turn_log: Optional[List[Dict[str, Any]]] = None,
    think: bool = True,
) -> Dict[str, Any]:
    """think=False answers much faster; meant for reading facts out of text."""
    turn_log = [] if turn_log is None else turn_log
    config = nvidia_config(api_key=api_key, base_url=base_url, model=model)
    payload = _build_payload(messages, config["model"], system_instruction, enable_tools)
    if not think:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    for _ in range(max_tool_rounds + 1):
        choices = _request(payload, config).get("choices") or []
        if not choices:
            raise RuntimeError("NVIDIA response contained no choices.")
        message = choices[0].get("message") or {}
        if not message.get("tool_calls"):
            return {"text": message.get("content") or "", "model": config["model"], "provider": "nvidia", "connected": True}
        _run_tool_calls(payload, message.get("content"), message["tool_calls"], turn_log)
    raise RuntimeError("NVIDIA model exceeded the safe tool-call round limit.")


def _collect_tool_calls(pieces: Dict[int, Dict[str, Any]], delta: Dict[str, Any]) -> None:
    """Tool calls arrive in fragments: the name once, the arguments a few characters at a time."""
    for part in delta.get("tool_calls") or []:
        call = pieces.setdefault(part.get("index", 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        call["id"] = part.get("id") or call["id"]
        function = part.get("function") or {}
        call["function"]["name"] += function.get("name") or ""
        call["function"]["arguments"] += function.get("arguments") or ""


def stream_nvidia_chat_response(
    messages: List[Dict[str, str]], model: Optional[str] = None, api_key: Optional[str] = None,
    system_instruction: Optional[str] = None, enable_tools: bool = True, base_url: Optional[str] = None,
) -> Iterator[str]:
    """Yields text as the model writes it, running any tools it asks for in between."""
    config = nvidia_config(api_key=api_key, base_url=base_url, model=model)
    payload = _build_payload(messages, config["model"], system_instruction, enable_tools)
    turn_log: List[Dict[str, Any]] = []
    said_anything = False
    try:
        for _ in range(MAX_TOOL_ROUNDS + 1):
            text, pieces = "", {}
            for delta in _stream_request(payload, config):
                _collect_tool_calls(pieces, delta)
                chunk = delta.get("content") or ""
                if chunk.strip() or text:
                    if not text and said_anything:
                        yield "\n\n"
                    text += chunk
                    said_anything = True
                    yield chunk
            if not pieces:
                if not said_anything:
                    yield describe_turn(turn_log)
                return
            _run_tool_calls(payload, text or None, [pieces[i] for i in sorted(pieces)], turn_log)
        raise RuntimeError("the model kept calling tools without answering")
    except RuntimeError as exc:
        if not turn_log and not said_anything:
            raise
        yield f"\n\nNVIDIA stopped before finishing ({exc})."
        if turn_log:
            yield "\n\n" + describe_turn(turn_log)
