"""
LLM Client Module for Google Gemini API.
Handles connection, configuration, and generation using google-genai SDK.
"""

import json
import logging
import os
from typing import Generator, List, Dict, Optional
from dotenv import load_dotenv
from google import genai
from google.genai import types

from rams import accounts
from rams.ai.runtime import ACTIVE_AI, MAX_TOOL_ROUNDS, describe_turn, execute_model_tool, model_tools

load_dotenv()
logger = logging.getLogger(__name__)

# Worth trying another model for: rate limited, or the service is struggling.
RETRYABLE_CODES = {429, 500, 503, 504}

# Default Gemini model - using gemini-3.5-flash-lite for higher free-tier limits and high speed
DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
DEFAULT_PROVIDER = os.getenv("RAMS_LLM_PROVIDER", "gemini").strip().lower()

# Curated list of popular Gemini models (high-quota fast models first)
RECOMMENDED_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
]


def get_gemini_client(api_key: Optional[str] = None) -> genai.Client:
    """
    Creates and returns a Gemini client instance.
    Falls back to GEMINI_API_KEY environment variable.
    """
    resolved_key = api_key or accounts.get_secret("GEMINI_API_KEY")
    if not resolved_key:
        raise ValueError(
            "There is no Gemini API key yet. Add one in Settings."
        )
    return genai.Client(api_key=resolved_key)


def list_available_models(api_key: Optional[str] = None) -> List[str]:
    """
    Fetches the live list of models from the Gemini API that support generateContent.
    """
    try:
        client = get_gemini_client(api_key)
        models = []
        for m in client.models.list():
            actions = getattr(m, "supported_actions", []) or []
            if "generateContent" in actions or not actions:
                name = m.name.replace("models/", "")
                models.append(name)
        return models if models else RECOMMENDED_MODELS
    except Exception as e:
        logger.warning("Could not list Gemini models: %s", e)
        return RECOMMENDED_MODELS


def stream_chat_response(
    messages: List[Dict[str, str]],
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    system_instruction: Optional[str] = None,
    enable_tools: bool = True,
    provider: Optional[str] = None,
) -> Generator[str, None, None]:
    """
    Streams responses from Gemini given a conversation history.
    Supports tool execution with honest error reporting.

    Args:
        messages: List of dicts with keys 'role' ('user' | 'assistant') and 'content'.
        model: Name of the Gemini model to use.
        api_key: Optional Gemini API key.
        system_instruction: Optional system instruction for RAMS.
        enable_tools: Whether to provide registered tools (calculator, memory search, etc.)

    Yields:
        Chunks of generated text.
    """
    active_provider = (provider or DEFAULT_PROVIDER).strip().lower()
    ACTIVE_AI.set((active_provider, model, api_key or accounts.get_secret("NVIDIA_API_KEY" if active_provider == "nvidia" else "GEMINI_API_KEY")))
    if active_provider == "nvidia":
        from rams.ai.nvidia import stream_nvidia_chat_response
        yield from stream_nvidia_chat_response(
            messages=messages,
            model=model,
            api_key=api_key or accounts.get_secret("NVIDIA_API_KEY"),
            system_instruction=system_instruction,
            enable_tools=enable_tools,
        )
        return
    if active_provider != "gemini":
        yield f"\n\n*(Unknown LLM provider '{active_provider}'. Choose gemini or nvidia.)*"
        return

    client = get_gemini_client(api_key)
    target_model = model or DEFAULT_MODEL

    # Convert chat history to Gemini contents format
    contents = []
    for msg in messages:
        role = "user" if msg["role"] == "user" else "model"
        contents.append(
            types.Content(
                role=role,
                parts=[types.Part.from_text(text=msg["content"])]
            )
        )

    config_kwargs = {}
    if system_instruction:
        config_kwargs["system_instruction"] = system_instruction

    turn_log: List[Dict] = []
    if enable_tools:
        config_kwargs["tools"] = model_tools(turn_log)
        # RAMS runs the tools itself: the SDK's automatic mode can end a stream without the final answer.
        config_kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
    config = types.GenerateContentConfig(**config_kwargs)

    models = [target_model] + [m for m in RECOMMENDED_MODELS if m != target_model][:2]
    said_anything = False
    for position, name in enumerate(models):
        try:
            for _ in range(MAX_TOOL_ROUNDS + 1):
                said_this_round, reply = False, []
                for chunk in client.models.generate_content_stream(model=name, contents=contents, config=config):
                    parts = chunk.candidates[0].content.parts if chunk.candidates and chunk.candidates[0].content else None
                    reply += parts or []
                    text = "".join(p.text for p in parts or [] if p.text and not p.thought)
                    if text:
                        if said_anything and not said_this_round:
                            yield "\n\n"
                        said_anything = said_this_round = True
                        yield text
                calls = [p.function_call for p in reply if p.function_call]
                if not calls:
                    if not said_anything or (turn_log and not said_this_round):
                        yield ("\n\n" if said_anything else "") + describe_turn(turn_log)
                    return
                # The reply goes back unchanged: Gemini 3 needs the thought signatures in it.
                contents.append(types.Content(role="model", parts=reply))
                contents.append(types.Content(role="user", parts=[_run_call(call, turn_log) for call in calls]))
            yield "\n\nI stopped after too many steps. " + describe_turn(turn_log)
            return
        except Exception as exc:
            code = getattr(exc, "code", None)
            logger.warning("Gemini model %s failed: %s", name, exc)
            # Never retry once something was said or done, or an action could run twice.
            if code in RETRYABLE_CODES and not turn_log and not said_anything and position + 1 < len(models):
                continue
            yield f"\n\n{_explain_error(exc, code, name)}"
            if turn_log:
                yield "\n\n" + describe_turn(turn_log)
            return


def _run_call(call: types.FunctionCall, turn_log: List[Dict]) -> types.Part:
    result = execute_model_tool(call.name, dict(call.args or {}), turn_log)
    # Through JSON so that dates and database rows become plain values.
    part = types.Part.from_function_response(name=call.name, response={"result": json.loads(json.dumps(result, default=str))})
    part.function_response.id = call.id
    return part


def _explain_error(exc: Exception, code: Optional[int], model: str) -> str:
    if code == 429:
        return "Gemini's usage limit has been reached. Wait a minute, or choose another model in Settings."
    if code in (401, 403) or "API key" in str(exc):
        return "Gemini rejected the API key. Check it in Settings."
    if code == 404:
        return f"The model '{model}' is not available. Choose another in Settings."
    return f"Gemini could not answer ({exc})."
