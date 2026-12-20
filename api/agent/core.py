import json
import os
import asyncio
import datetime
import logging
import functools
from typing import Optional
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from sarvamai import AsyncSarvamAI
from .models import IncomingMessage, AgentResponse
from .prompts import SYSTEM_PROMPT
from .tools import TOOLS
from .memory_store import save_memory, search_memory, update_memory
from .reminder import create_reminder, update_reminder, cancel_reminder, cancel_all_reminders
from .conversation_store import get_conversation_context, add_conversation_turn

load_dotenv()

logger = logging.getLogger(__name__)

api_key = os.getenv("SARVAM_API_KEY")
if not api_key:
    raise RuntimeError("SARVAM_API_KEY is not configured")

sarvam_client = AsyncSarvamAI(api_subscription_key=api_key)

LLM_MODEL = "sarvam-105b-conversations"
DEFAULT_TIMEZONE = "Asia/Kolkata"

# Flat schema without `anyOf` (nullable `anyOf` causes Sarvam json_schema decoding to loop on `null`)
_AGENT_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {
            "type": "string",
            "enum": ["text", "image", "document", "video", "not_found"],
        },
        "message": {"type": "string"},
        "path": {"type": "string"},
    },
    "required": ["type", "message", "path"],
    "additionalProperties": False,
}


async def _call_llm(messages: list) -> object:
    """
    First LLM call (with tools) using Sarvam AI.
    """
    return await sarvam_client.chat.completions(
        model=LLM_MODEL,
        messages=messages,
        tools=TOOLS,
    )


async def _call_llm_parse(messages: list) -> AgentResponse:
    """
    Final structured LLM call returning a validated AgentResponse.
    Sarvam requires `tools` to remain present when tool messages exist in history,
    so `tool_choice="none"` is passed alongside `response_format`.
    """
    response = await sarvam_client.chat.completions(
        model=LLM_MODEL,
        messages=messages,
        tools=TOOLS,
        tool_choice="none",
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "AgentResponse",
                "strict": True,
                "schema": _AGENT_RESPONSE_SCHEMA,
            },
        },
    )
    raw_content = (
        (response.choices[0].message.content if response.choices else None) or ""
    ).strip()
    parsed = AgentResponse.model_validate_json(raw_content)
    if parsed.type not in ("image", "video", "document") or (
        parsed.path is not None and parsed.path.strip().lower() in ("", "null", "none")
    ):
        parsed = parsed.model_copy(update={"path": None})
    return parsed


def _resolve_user_timezone(user_timezone: Optional[str]) -> tuple[str, datetime.datetime]:
    """
    Returns (valid_iana_tz_name, current_local_datetime) independent of host OS timezone.
    Falls back to DEFAULT_TIMEZONE if `user_timezone` is missing or invalid.
    """
    tz_name = (user_timezone or "").strip() or DEFAULT_TIMEZONE
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        logger.warning("Invalid timezone '%s'; falling back to %s.", tz_name, DEFAULT_TIMEZONE)
        tz_name = DEFAULT_TIMEZONE
        tz = ZoneInfo(DEFAULT_TIMEZONE)
    return tz_name, datetime.datetime.now(tz)


def _run_tool(
    name: str,
    args: dict,
    user_id: int = None,
    user_timezone: Optional[str] = None,
) -> str:
    """
    Dispatches a tool call synchronously — must be called via run_in_executor
    since memory/reminder tools do blocking network or DB I/O.
    user_id is the ID of the authenticated user who triggered the request.
    """
    tz_name = (user_timezone or "").strip() or DEFAULT_TIMEZONE
    if name == "save_memory":
        return save_memory(
            user_id=user_id,
            memory_type=args.get("memory_type"),
            content=args.get("content"),
            metadata=args.get("metadata")
        )
    elif name == "search_memory":
        return search_memory(
            user_id=user_id,
            query=args.get("query"),
            memory_type=args.get("memory_type")
        )
    elif name == "update_memory":
        return update_memory(
            user_id=user_id,
            query=args.get("query"),
            memory_type=args.get("memory_type"),
            content=args.get("content"),
            metadata=args.get("metadata")
        )
    elif name == "create_reminder":
        return create_reminder(
            message=args.get("message"),
            due_at=args.get("due_at"),
            timezone=tz_name,
            user_id=user_id
        )
    elif name == "update_reminder":
        return update_reminder(
            message=args.get("message"),
            due_at=args.get("due_at"),
            original_due_at=args.get("original_due_at"),
            timezone=tz_name,
            user_id=user_id
        )
    elif name == "cancel_reminder":
        return cancel_reminder(
            message=args.get("message"),
            original_due_at=args.get("original_due_at"),
            timezone=tz_name,
            user_id=user_id
        )
    elif name == "cancel_all_reminders":
        return cancel_all_reminders(
            topic=args.get("topic"),
            target_date=args.get("target_date"),
            confirmed=bool(args.get("confirmed", False)),
            timezone=tz_name,
            user_id=user_id
        )
    else:
        return f"Unknown tool: {name}"


async def process_message(
    message: IncomingMessage,
    user_id: int = None,
    user_timezone: Optional[str] = None,
) -> AgentResponse | dict | str:
    """
    Main entry point for handling incoming messages from the FastAPI app.
    LLM calls use AsyncSarvamAI natively; blocking SQL/Qdrant calls are offloaded
    to a thread pool via run_in_executor so the asyncio event loop is never blocked.
    """
    loop = asyncio.get_running_loop()
    tz_name, now_local = _resolve_user_timezone(user_timezone)
    current_time = now_local.isoformat(timespec='seconds')

    # Format incoming message context into a user prompt
    parts = [f"Type: {message.type}"]
    if message.path:
        label = "URL" if message.type == "link" else "File Path"
        parts.append(f"{label}: {message.path}")
    if message.caption:
        parts.append(f"Caption: {message.caption}")
    user_content = "\n".join(parts)

    user_content_with_time = f"Current Time: {current_time}\nUser Message: {user_content}"

    # Fetch persistent conversation history for this user
    history = await loop.run_in_executor(
        None, functools.partial(get_conversation_context, user_id)
    ) if user_id else []

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        *history,
        {"role": "user", "content": user_content_with_time}
    ]

    try:
        # --- First LLM call ---
        response = await _call_llm(messages)
        assistant_msg = response.choices[0].message

        if not assistant_msg.tool_calls:
            assistant_text = assistant_msg.content or ""
            # Filter out out-of-scope refusals from polluting context
            is_out_of_scope = (
                "personal memory assistant" in assistant_text.lower()
                and "only help" in assistant_text.lower()
            )
            if user_id:
                await loop.run_in_executor(
                    None, functools.partial(add_conversation_turn, user_id, user_content, assistant_text, is_out_of_scope)
                )

            return {
                "type": "text",
                "message": assistant_text,
                "path": None
            }

        # Serialize assistant message with tool_calls as a plain dict for Sarvam API
        assistant_entry: dict = {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": tc.type,
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in assistant_msg.tool_calls
            ],
        }
        if assistant_msg.content:
            assistant_entry["content"] = assistant_msg.content
        messages.append(assistant_entry)

        # --- Tool calls (each offloaded to executor since they're blocking) ---
        for tool_call in assistant_msg.tool_calls:
            name = tool_call.function.name
            try:
                args = json.loads(tool_call.function.arguments or "{}")
            except json.JSONDecodeError as parse_err:
                logger.warning("Invalid JSON arguments for tool %s: %s", name, parse_err)
                result = f"Error parsing arguments for tool '{name}': {parse_err}"
            else:
                result = await loop.run_in_executor(
                    None, functools.partial(_run_tool, name, args, user_id, tz_name)
                )

            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": result
            })

        # --- Final structured LLM call ---
        parsed_response = await _call_llm_parse(messages)

        # Persist conversation turn into context memory
        if user_id and parsed_response:
            assistant_summary = parsed_response.message or f"Completed action: {parsed_response.type}"
            await loop.run_in_executor(
                None, functools.partial(add_conversation_turn, user_id, user_content, assistant_summary, False)
            )

        return parsed_response

    except Exception:
        logger.exception("Error processing message")
        return "Something went wrong while processing your request."
