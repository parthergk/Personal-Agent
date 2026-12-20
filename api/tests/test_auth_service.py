from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import auth_service


def test_registration_url_uses_frontend_url_or_default(monkeypatch):
    monkeypatch.delenv("FRONTEND_URL", raising=False)
    assert auth_service._get_registration_url() == "https://vxyak.in/register"
    assert "vxyak.vercel.app" not in auth_service._build_unregistered_message()

    monkeypatch.setenv("FRONTEND_URL", "https://vxyak.in/")
    assert auth_service._get_registration_url() == "https://vxyak.in/register"
    assert "https://vxyak.in/register" in auth_service._build_unregistered_message()


@pytest.mark.asyncio
async def test_unregistered_sender_receives_updated_registration_link(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://vxyak.in")
    auth_service._MEMORY_AUTH.clear()
    auth_service._MEMORY_NOTICE_COOLDOWN.clear()

    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = None

    with (
        patch.object(auth_service.redis, "get", new=AsyncMock(side_effect=ConnectionError("no redis"))),
        patch.object(auth_service.redis, "set", new=AsyncMock(side_effect=ConnectionError("no redis"))),
        patch.object(auth_service, "SessionLocal", return_value=fake_db),
        patch.object(auth_service, "send_whatsapp_message", new=AsyncMock()) as mock_send,
    ):
        result = await auth_service.verifying_authentication("919876543210")

    assert result is None
    mock_send.assert_awaited_once()
    sent_msg = mock_send.await_args.kwargs["message"]
    assert "https://vxyak.in/register" in sent_msg
    assert "vxyak.vercel.app" not in sent_msg
