import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent import core
from agent.models import AgentResponse, IncomingMessage


def _make_chat_response(content=None, tool_calls=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=content,
                    tool_calls=tool_calls,
                )
            )
        ]
    )


def _make_tool_call(call_id: str, name: str, arguments: str):
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


@pytest.mark.asyncio
async def test_process_message_plain_text_uses_sarvam_105b_conversations():
    msg = IncomingMessage(type="text", caption="Hello!")
    mock_completions = AsyncMock(
        return_value=_make_chat_response(content="Hey! How can I help you today? 😊")
    )

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "get_conversation_context", return_value=[]),
        patch.object(core, "add_conversation_turn") as mock_add_turn,
    ):
        res = await core.process_message(msg, user_id=1)

    mock_completions.assert_awaited_once()
    assert mock_completions.await_args.kwargs["model"] == "sarvam-105b-conversations"
    assert res == {
        "type": "text",
        "message": "Hey! How can I help you today? 😊",
        "path": None,
    }
    mock_add_turn.assert_called_once()
    assert mock_add_turn.call_args.args[3] is False


@pytest.mark.asyncio
async def test_process_message_filters_out_of_scope_refusal():
    msg = IncomingMessage(type="text", caption="Write a Python quicksort")
    refusal = (
        "I'm your personal memory assistant, so I can only help you remember notes, "
        "find saved items, and set reminders! 😊"
    )
    mock_completions = AsyncMock(return_value=_make_chat_response(content=refusal))

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "get_conversation_context", return_value=[]),
        patch.object(core, "add_conversation_turn") as mock_add_turn,
    ):
        res = await core.process_message(msg, user_id=1)

    assert res["message"] == refusal
    assert mock_add_turn.call_args.args[3] is True


@pytest.mark.asyncio
async def test_process_message_tool_call_and_structured_response():
    msg = IncomingMessage(type="text", caption="Remind me tomorrow at 9am to buy milk")
    tc = _make_tool_call(
        "call-1",
        "create_reminder",
        json.dumps({"message": "buy milk", "due_at": "2026-11-29T09:00:00+05:30"}),
    )

    first_resp = _make_chat_response(content=None, tool_calls=[tc])
    second_resp = _make_chat_response(
        content=json.dumps(
            {
                "type": "text",
                "message": "Reminder set for tomorrow at 9:00 AM! ⏰",
                "path": "/should/be/cleared",
            }
        )
    )
    mock_completions = AsyncMock(side_effect=[first_resp, second_resp])
    mock_run_tool = MagicMock(return_value="Successfully created reminder #1")

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "_run_tool", new=mock_run_tool),
        patch.object(core, "get_conversation_context", return_value=[]),
        patch.object(core, "add_conversation_turn") as mock_add_turn,
    ):
        res = await core.process_message(msg, user_id=7)

    assert isinstance(res, AgentResponse)
    assert res.type == "text"
    assert res.message == "Reminder set for tomorrow at 9:00 AM! ⏰"
    assert res.path is None

    assert mock_completions.await_count == 2
    second_kwargs = mock_completions.await_args_list[1].kwargs
    assert second_kwargs["model"] == "sarvam-105b-conversations"
    assert second_kwargs["tool_choice"] == "none"
    assert second_kwargs["tools"] == core.TOOLS
    assert second_kwargs["response_format"]["type"] == "json_schema"
    mock_run_tool.assert_called_once_with(
        "create_reminder",
        {"message": "buy milk", "due_at": "2026-11-29T09:00:00+05:30"},
        7,
        "Asia/Kolkata",
    )
    mock_add_turn.assert_called_once()


@pytest.mark.asyncio
async def test_process_message_uses_user_timezone_instead_of_host_timezone():
    msg = IncomingMessage(type="text", caption="Remind me at 6pm")
    tc = _make_tool_call(
        "call-tz",
        "create_reminder",
        json.dumps({"message": "evening walk", "due_at": "2026-12-20T18:00:00"}),
    )
    first_resp = _make_chat_response(content=None, tool_calls=[tc])
    second_resp = _make_chat_response(
        content=json.dumps({"type": "text", "message": "Reminder set!", "path": None})
    )
    mock_completions = AsyncMock(side_effect=[first_resp, second_resp])
    mock_run_tool = MagicMock(return_value="Successfully created reminder")

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "_run_tool", new=mock_run_tool),
        patch.object(core, "get_conversation_context", return_value=[]),
        patch.object(core, "add_conversation_turn"),
    ):
        await core.process_message(msg, user_id=7, user_timezone="America/New_York")

    first_messages = mock_completions.await_args_list[0].kwargs["messages"]
    user_prompt = next(m["content"] for m in first_messages if m.get("role") == "user")
    # Current Time in prompt must reflect America/New_York (-05:00 / -04:00), not UTC (+00:00)
    assert ("-05:00" in user_prompt) or ("-04:00" in user_prompt)
    mock_run_tool.assert_called_once_with(
        "create_reminder",
        {"message": "evening walk", "due_at": "2026-12-20T18:00:00"},
        7,
        "America/New_York",
    )


@pytest.mark.asyncio
async def test_process_message_defaults_to_asia_kolkata_offset():
    msg = IncomingMessage(type="text", caption="Hi")
    mock_completions = AsyncMock(return_value=_make_chat_response(content="Hello!"))

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "get_conversation_context", return_value=[]),
        patch.object(core, "add_conversation_turn"),
    ):
        await core.process_message(msg, user_id=1)

    user_prompt = mock_completions.await_args.kwargs["messages"][-1]["content"]
    assert "+05:30" in user_prompt


@pytest.mark.asyncio
async def test_process_message_handles_invalid_tool_json():
    msg = IncomingMessage(type="text", caption="Save note")
    tc = _make_tool_call("call-bad", "save_memory", "{invalid json")

    first_resp = _make_chat_response(content=None, tool_calls=[tc])
    second_resp = _make_chat_response(
        content=json.dumps({"type": "text", "message": "Please try again.", "path": None})
    )
    mock_completions = AsyncMock(side_effect=[first_resp, second_resp])

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "_run_tool") as mock_run_tool,
        patch.object(core, "get_conversation_context", return_value=[]),
        patch.object(core, "add_conversation_turn"),
    ):
        res = await core.process_message(msg, user_id=1)

    mock_run_tool.assert_not_called()
    assert isinstance(res, AgentResponse)
    assert res.message == "Please try again."


@pytest.mark.asyncio
async def test_process_message_exception_returns_fallback_text():
    msg = IncomingMessage(type="text", caption="Hi")
    mock_completions = AsyncMock(side_effect=RuntimeError("API down"))

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "get_conversation_context", return_value=[]),
    ):
        res = await core.process_message(msg, user_id=1)

    assert res == "Something went wrong while processing your request."


@pytest.mark.asyncio
async def test_agent_response_schema_is_flat_and_normalizes_null_path():
    assert "anyOf" not in json.dumps(core._AGENT_RESPONSE_SCHEMA)

    msg = IncomingMessage(type="text", caption="Show photo")
    tc = _make_tool_call("call-img", "search_memory", json.dumps({"query": "photo"}))
    first_resp = _make_chat_response(content=None, tool_calls=[tc])
    second_resp = _make_chat_response(
        content=json.dumps({"type": "image", "message": "Here it is!", "path": "null"})
    )
    mock_completions = AsyncMock(side_effect=[first_resp, second_resp])

    with (
        patch.object(core.sarvam_client.chat, "completions", new=mock_completions),
        patch.object(core, "_run_tool", return_value="[]"),
        patch.object(core, "get_conversation_context", return_value=[]),
        patch.object(core, "add_conversation_turn"),
    ):
        res = await core.process_message(msg, user_id=1)

    assert isinstance(res, AgentResponse)
    assert res.path is None
