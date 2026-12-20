import hashlib
import hmac
import json
import logging
import os
import time
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response, status
from fastapi.responses import PlainTextResponse

from agent import process_message
from processors import preprocess_message
from services import (
    get_msg,
    send_whatsapp_message,
    mark_as_read_and_typing,
    verifying_authentication,
)
from services.otp_service import redis

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Webhook"])

_MESSAGE_DEDUP_TTL_SECONDS = 600
_SEEN_MESSAGES: dict[str, float] = {}
_MEDIA_RESPONSE_TYPES = {"image", "video", "document", "audio"}


@router.get("/webhook")
async def verify_webhook(
    mode: str | None = Query(None, alias="hub.mode"),
    token: str | None = Query(None, alias="hub.verify_token"),
    challenge: str | None = Query(None, alias="hub.challenge"),
):
    """WhatsApp Business API Webhook verification (Meta Cloud API).

    Meta sends a GET request with hub.mode, hub.verify_token, and hub.challenge
    to verify endpoint ownership.
    """
    verify_token = os.getenv("WHATSAPP_VERIFY_TOKEN")

    if mode == "subscribe" and verify_token and token == verify_token:
        logger.info("WhatsApp webhook verified successfully.")
        return PlainTextResponse(content=challenge or "", status_code=status.HTTP_200_OK)

    logger.warning("WhatsApp webhook verification failed: mode=%s, token_match=%s", mode, token == verify_token)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Verification token mismatch",
    )


def _verify_whatsapp_signature(raw_body: bytes, signature_header: str | None) -> None:
    """
    Verifies Meta's X-Hub-Signature-256 HMAC-SHA256 header against the raw request body.
    Fails closed when WHATSAPP_APP_SECRET is set or when running in production.
    """
    app_secret = (os.getenv("WHATSAPP_APP_SECRET") or "").strip()
    is_production = os.getenv("ENVIRONMENT", "development").lower() == "production"

    if not app_secret:
        if is_production:
            logger.error("WHATSAPP_APP_SECRET is missing in production; rejecting webhook.")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Webhook signature verification is not configured",
            )
        logger.warning("WHATSAPP_APP_SECRET is not set; skipping X-Hub-Signature-256 check in development.")
        return

    if not signature_header or not signature_header.startswith("sha256="):
        logger.warning("Missing or malformed X-Hub-Signature-256 header.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid webhook signature",
        )

    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected, signature_header.strip().lower()):
        logger.warning("X-Hub-Signature-256 verification failed.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid webhook signature",
        )


async def _claim_message_id(message_id: str) -> bool:
    """
    Atomically claims a WhatsApp message ID (wamid) for processing so Meta retries
    never cause duplicate handling. Returns True if newly claimed, False if duplicate.
    """
    key = f"wa:msg:{message_id}"
    try:
        claimed = await redis.set(key, "1", ex=_MESSAGE_DEDUP_TTL_SECONDS, nx=True)
        return bool(claimed)
    except Exception:
        now = time.time()
        expired = [k for k, exp in _SEEN_MESSAGES.items() if exp <= now]
        for k in expired:
            _SEEN_MESSAGES.pop(k, None)

        if message_id in _SEEN_MESSAGES:
            return False
        _SEEN_MESSAGES[message_id] = now + _MESSAGE_DEDUP_TTL_SECONDS
        return True


async def _handle_single_message(message: dict) -> None:
    sender = message.get("from")
    message_id = message.get("id")

    if message_id and not await _claim_message_id(message_id):
        logger.info("Skipping duplicate WhatsApp webhook message_id=%s", message_id)
        return

    # Mark message as read (blue ticks) and show typing indicator immediately
    if message_id:
        await mark_as_read_and_typing(message_id)

    # Verify sender authentication (registered and verified)
    auth_user = await verifying_authentication(sender) if sender else None
    if not auth_user:
        return

    # 1. Parse raw webhook message into structured IncomingMessage
    incoming_msg = await get_msg(message)
    if not incoming_msg:
        return

    # 2. Preprocess (image analysis, Sarvam audio transcription, documents, etc.)
    preprocess_response = await preprocess_message(incoming_msg)

    # 3. Process with LLM Agent
    response = await process_message(
        preprocess_response,
        user_id=auth_user.get("user_id"),
        user_timezone=auth_user.get("timezone"),
    )

    # 4. Send response back to user
    res_type = getattr(response, "type", None) or (response.get("type") if isinstance(response, dict) else "text")
    res_path = getattr(response, "path", None) or (response.get("path") if isinstance(response, dict) else None)
    clean_text = getattr(response, "message", None) or (
        response.get("message") if isinstance(response, dict) else (response if isinstance(response, str) else "")
    )

    if res_path and not os.path.isabs(res_path) and not os.path.exists(res_path):
        candidate = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", res_path))
        if os.path.exists(candidate):
            res_path = candidate

    if not sender:
        return

    if res_type in _MEDIA_RESPONSE_TYPES and res_path and os.path.exists(res_path):
        await send_whatsapp_message(to=sender, message=clean_text, type=res_type, path=res_path)
    elif clean_text:
        await send_whatsapp_message(to=sender, message=clean_text)


async def _process_webhook_payload(data: object) -> None:
    """
    Processes incoming WhatsApp webhook messages asynchronously in the background
    after returning 200 OK to Meta.
    """
    if not isinstance(data, dict):
        return

    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for message in value.get("messages", []):
                try:
                    await _handle_single_message(message)
                except Exception:
                    logger.exception(
                        "Error processing WhatsApp message_id=%s in background",
                        message.get("id"),
                    )


@router.post("/webhook")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    raw_body = await request.body()
    _verify_whatsapp_signature(raw_body, request.headers.get("X-Hub-Signature-256"))

    try:
        data = json.loads(raw_body)
    except Exception:
        data = raw_body

    logger.debug("[WhatsApp Webhook Received]: %s", data)

    if isinstance(data, dict):
        background_tasks.add_task(_process_webhook_payload, data)

    return Response(content="EVENT_RECEIVED", status_code=status.HTTP_200_OK)
