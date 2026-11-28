from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sarvamai.core.api_error import ApiError

from processors import image as image_processor


def _make_response(text: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


@pytest.mark.asyncio
async def test_process_image_missing_file(tmp_path):
    missing = tmp_path / "does_not_exist.jpg"
    res = await image_processor.process_image(str(missing), None, "image/jpeg")

    assert res.type == "image"
    assert res.caption.startswith("[Image Error]:")


@pytest.mark.asyncio
async def test_process_image_with_caption_skips_api(tmp_path):
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"fake-jpg-bytes")

    with patch.object(
        image_processor.sarvam_client.chat,
        "completions_v2",
        new_callable=AsyncMock,
    ) as mock_call:
        res = await image_processor.process_image(str(img), "Save this receipt", "image/jpeg")

    mock_call.assert_not_called()
    assert res.type == "image"
    assert res.caption == "Save this receipt"


@pytest.mark.asyncio
async def test_process_image_uses_gemma4(tmp_path):
    img = tmp_path / "photo.png"
    img.write_bytes(b"fake-png-bytes")
    expected = "Ask the user. You uploaded a receipt photo. Do you want to save it?"

    with patch.object(
        image_processor.sarvam_client.chat,
        "completions_v2",
        new=AsyncMock(return_value=_make_response(expected)),
    ) as mock_call:
        res = await image_processor.process_image(str(img), None, "image/png; charset=utf-8")

    mock_call.assert_awaited_once()
    kwargs = mock_call.await_args.kwargs
    assert kwargs["model"] == "gemma4"
    content = kwargs["messages"][0]["content"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert res.caption == expected


@pytest.mark.asyncio
async def test_process_image_retries_5xx_then_succeeds(tmp_path):
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"fake-jpg-bytes")
    expected = "Ask the user. You uploaded a screenshot. Do you want to save it?"

    mock_call = AsyncMock(
        side_effect=[
            ApiError(status_code=503, body="Service Unavailable"),
            _make_response(expected),
        ]
    )

    with (
        patch.object(image_processor.sarvam_client.chat, "completions_v2", new=mock_call),
        patch.object(image_processor.asyncio, "sleep", new=AsyncMock()),
    ):
        res = await image_processor.process_image(str(img), None, "image/jpeg")

    assert mock_call.await_count == 2
    assert res.caption == expected


@pytest.mark.asyncio
async def test_process_image_does_not_retry_4xx(tmp_path):
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"fake-jpg-bytes")

    mock_call = AsyncMock(side_effect=ApiError(status_code=400, body="Bad Request"))

    with patch.object(image_processor.sarvam_client.chat, "completions_v2", new=mock_call):
        res = await image_processor.process_image(str(img), None, "image/jpeg")

    assert mock_call.await_count == 1
    assert res.caption.startswith("[Image Error]:")


@pytest.mark.asyncio
async def test_process_image_prepends_ask_the_user_prefix(tmp_path):
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"fake-jpg-bytes")
    model_reply = "You uploaded a screenshot of a social media profile. Do you want to save it?"

    with patch.object(
        image_processor.sarvam_client.chat,
        "completions_v2",
        new=AsyncMock(return_value=_make_response(model_reply)),
    ):
        res = await image_processor.process_image(str(img), None, "image/jpeg")

    assert res.caption == f"Ask the user. {model_reply}"
