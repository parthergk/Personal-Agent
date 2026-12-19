import hashlib
import hmac
import json
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.webhook import router


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_webhook_get_verification(monkeypatch):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "verify-secret")
    client = _build_client()

    ok = client.get(
        "/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "verify-secret", "hub.challenge": "12345"},
    )
    assert ok.status_code == 200
    assert ok.text == "12345"

    bad = client.get(
        "/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "12345"},
    )
    assert bad.status_code == 403


def test_webhook_post_accepts_valid_signature(monkeypatch):
    secret = "meta-app-secret"
    monkeypatch.setenv("WHATSAPP_APP_SECRET", secret)
    monkeypatch.setenv("ENVIRONMENT", "production")

    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {"id": "wamid.1", "from": "919876543210", "type": "text", "text": {"body": "Hi"}}
                            ]
                        }
                    }
                ]
            }
        ]
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = _sign(raw, secret)
    client = _build_client()

    with (
        patch("routes.webhook.mark_as_read_and_typing", new=AsyncMock()) as mock_read,
        patch("routes.webhook.verifying_authentication", new=AsyncMock(return_value=None)) as mock_auth,
    ):
        res = client.post(
            "/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )

    assert res.status_code == 200
    assert res.text == "EVENT_RECEIVED"
    mock_read.assert_awaited_once_with("wamid.1")
    mock_auth.assert_awaited_once_with("919876543210")


def test_webhook_post_rejects_missing_or_invalid_signature(monkeypatch):
    secret = "meta-app-secret"
    monkeypatch.setenv("WHATSAPP_APP_SECRET", secret)
    monkeypatch.setenv("ENVIRONMENT", "production")

    payload = {"entry": [{"changes": [{"value": {"messages": [{"id": "wamid.1", "from": "919876543210"}]}}]}]}
    raw = json.dumps(payload).encode("utf-8")
    client = _build_client()

    with (
        patch("routes.webhook.mark_as_read_and_typing", new=AsyncMock()) as mock_read,
        patch("routes.webhook.verifying_authentication", new=AsyncMock()) as mock_auth,
    ):
        missing = client.post("/webhook", content=raw, headers={"Content-Type": "application/json"})
        wrong_sig = client.post(
            "/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + "0" * 64},
        )
        tampered = client.post(
            "/webhook",
            content=b'{"entry":[]}',
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw, secret)},
        )

    assert missing.status_code == 403
    assert wrong_sig.status_code == 403
    assert tampered.status_code == 403
    mock_read.assert_not_called()
    mock_auth.assert_not_called()


def test_webhook_post_fails_closed_in_production_without_secret(monkeypatch):
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")

    client = _build_client()
    res = client.post("/webhook", json={"entry": []})
    assert res.status_code == 500


def test_webhook_post_allows_unsigned_in_dev_when_secret_unset(monkeypatch):
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")

    client = _build_client()
    res = client.post("/webhook", json={"entry": []})
    assert res.status_code == 200
    assert res.text == "EVENT_RECEIVED"
