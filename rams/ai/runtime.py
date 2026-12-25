"""
The only path by which a language model may run RAMS tools.

- Every registered tool is offered to every provider, so the lists cannot drift apart.
- The model cannot confirm its own destructive actions: `confirmed` is hidden from it, and
  those calls become pending actions that only a click in the app can execute.
- Every call is written to action_log.
"""
from __future__ import annotations

import inspect
import json
import logging
import sqlite3
import typing
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from rams.db import get_db

logger = logging.getLogger(__name__)

HIDDEN_PARAMS = {"db_path", "confirmed", "weights"}
CONFIRM_TOOLS = {
    "delete_student_task", "delete_recurring_schedule", "delete_one_time_commitment",
    "remove_study_session", "pursue_opportunity",
}

# (provider, model, key) of the chat that is running, for tools that need the AI themselves.
ACTIVE_AI: ContextVar[Optional[Tuple[str, Optional[str], str]]] = ContextVar("active_ai", default=None)
MAX_TOOL_ROUNDS = 8  # model replies that may ask for tools before RAMS stops the turn


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log_action(tool: str, args: Dict[str, Any], status: str, detail: Optional[str] = None,
               confirmed_by_user: bool = False, db_path=None) -> None:
    try:
        with get_db(db_path) as conn:
            conn.execute(
                "INSERT INTO action_log (tool, args_json, status, confirmed_by_user, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?);",
                (tool, json.dumps(args, default=str)[:1000], status, int(confirmed_by_user),
                 (detail or "")[:500] or None, _now()))
    except sqlite3.Error as exc:
        logger.error("Could not write the action log: %s", exc)


def list_action_log(limit: int = 100, db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM action_log ORDER BY id DESC LIMIT ?;", (limit,))]


def _run(name: str, args: Dict[str, Any], db_path=None) -> Dict[str, Any]:
    from rams.ai.tools import TOOLS_REGISTRY, execute_tool
    fn = TOOLS_REGISTRY.get(name)
    if db_path is not None and fn and "db_path" in inspect.signature(fn).parameters:
        args = {**args, "db_path": db_path}
    return execute_tool(name, args)


def _outcome(response: Dict[str, Any]) -> tuple:
    """A tool can run without raising and still report success=False; treat both as failure."""
    result = response.get("result")
    if not response.get("success"):
        return False, response.get("error")
    if isinstance(result, dict) and result.get("success") is False:
        return False, result.get("error") or result.get("message")
    return True, result.get("message") if isinstance(result, dict) else None


def execute_model_tool(name: str, args: Dict[str, Any], turn_log: Optional[List[Dict[str, Any]]] = None,
                       db_path=None) -> Dict[str, Any]:
    # NVIDIA sometimes writes a missing value as the word "None".
    args = {k: v for k, v in (args or {}).items() if k not in HIDDEN_PARAMS and v not in ("None", "null")}
    response = _run(name, args, db_path)
    result = response.get("result")
    if name in CONFIRM_TOOLS and response.get("success") and isinstance(result, dict) and result.get("confirmation_required"):
        action_id = _queue(name, args, result["message"], db_path)
        response = {"success": True, "result": {
            "confirmation_required": True, "pending_action_id": action_id, "executed": False,
            "message": f"NOT DONE YET. {result['message']} The student must click Confirm in the app.",
        }}
        status, detail = "awaiting_confirmation", result["message"]
    else:
        ok, detail = _outcome(response)
        status = "success" if ok else "failed"
    log_action(name, args, status, detail, db_path=db_path)
    if turn_log is not None:
        turn_log.append({"tool": name, "status": status, "detail": detail})
    return response


# ── Confirmations ────────────────────────────────────────────────────────────

def _queue(tool: str, args: Dict[str, Any], message: str, db_path=None) -> int:
    payload = json.dumps(args, sort_keys=True, default=str)
    with get_db(db_path) as conn:
        row = conn.execute("SELECT id FROM pending_actions WHERE tool = ? AND args_json = ? AND status = 'pending';",
                           (tool, payload)).fetchone()
        if row:
            return row["id"]
        return conn.execute("INSERT INTO pending_actions (tool, args_json, message, created_at) VALUES (?, ?, ?, ?);",
                            (tool, payload, message, _now())).lastrowid


def list_pending_actions(db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM pending_actions WHERE status = 'pending' ORDER BY id;")]


def resolve_pending_action(action_id: int, confirm: bool, db_path=None) -> Dict[str, Any]:
    """Called by the app when the student clicks. Never exposed to a model."""
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM pending_actions WHERE id = ?;", (action_id,)).fetchone()
        claimed = conn.execute(
            "UPDATE pending_actions SET status = ?, resolved_at = ? WHERE id = ? AND status = 'pending';",
            ("confirmed" if confirm else "cancelled", _now(), action_id)).rowcount
    if not row or not claimed:
        return {"success": False, "message": "This request was already handled."}
    args = json.loads(row["args_json"])
    if not confirm:
        log_action(row["tool"], args, "cancelled", row["message"], True, db_path)
        return {"success": True, "message": "Cancelled. Nothing was changed."}
    ok, detail = _outcome(_run(row["tool"], {**args, "confirmed": True}, db_path))
    log_action(row["tool"], args, "success" if ok else "failed", detail, True, db_path)
    return {"success": ok, "message": detail or ("Done." if ok else "The action failed.")}


# ── Provider adapters ────────────────────────────────────────────────────────

def public_parameters(fn: Callable) -> List[inspect.Parameter]:
    """The parameters a model may set, with resolved type hints."""
    hints = typing.get_type_hints(fn)
    params = []
    for name, p in inspect.signature(fn).parameters.items():
        if name in HIDDEN_PARAMS:
            continue
        hint = hints.get(name, str)
        if hint == typing.Union[str, List[str]]:
            hint = str
        params.append(p.replace(annotation=hint, kind=inspect.Parameter.POSITIONAL_OR_KEYWORD))
    return params


def model_tools(turn_log: Optional[List[Dict[str, Any]]] = None, db_path=None) -> List[Callable]:
    """Python callables for SDKs that build declarations from functions, such as google-genai."""
    from rams.ai.tools import TOOLS_REGISTRY

    def wrap(name: str, fn: Callable) -> Callable:
        params = public_parameters(fn)

        def call(*args, **kwargs):
            kwargs.update(zip([p.name for p in params], args))
            return execute_model_tool(name, kwargs, turn_log, db_path)
        call.__name__ = call.__qualname__ = name
        call.__doc__ = inspect.getdoc(fn)
        call.__signature__ = inspect.Signature(params)
        call.__annotations__ = {p.name: p.annotation for p in params}
        return call
    return [wrap(name, fn) for name, fn in TOOLS_REGISTRY.items()]


def openai_tool_definitions() -> List[Dict[str, Any]]:
    from rams.ai.tools import TOOLS_REGISTRY

    def json_type(hint: Any) -> str:
        options = [a for a in typing.get_args(hint) if a is not type(None)] or [hint]
        return {bool: "boolean", int: "integer", float: "number"}.get(options[0], "string")
    definitions = []
    for name, fn in TOOLS_REGISTRY.items():
        params = public_parameters(fn)
        definitions.append({"type": "function", "function": {
            "name": name, "description": (inspect.getdoc(fn) or "")[:1000],
            "parameters": {"type": "object",
                           "properties": {p.name: {"type": json_type(p.annotation)} for p in params},
                           "required": [p.name for p in params if p.default is inspect.Parameter.empty]}}})
    return definitions


def describe_turn(turn_log: List[Dict[str, Any]]) -> str:
    """An honest account of what the tools did, for when the model says nothing or fails midway."""
    if not turn_log:
        return "The model returned no answer, and no action was taken. Please try again."
    icons = {"success": "✅", "failed": "❌", "awaiting_confirmation": "⏳"}
    words = {"success": "completed", "failed": "failed", "awaiting_confirmation": "waiting for you to confirm"}
    lines = ["The model gave no summary. This is what actually happened:"]
    for entry in turn_log:
        line = f"- {icons[entry['status']]} `{entry['tool']}` {words[entry['status']]}"
        lines.append(line + (f": {entry['detail']}" if entry["detail"] else ""))
    return "\n".join(lines)

