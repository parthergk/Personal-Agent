from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sarvamai.core.api_error import ApiError

from processors import audio as audio_processor


def _make_response(transcript: str):
    return SimpleNamespace(transcript=transcript)


@pytest.mark.asyncio
async def test_process_audio_missing_file(tmp_path):
    missing = tmp_path / "missing.ogg"
    res = await audio_processor.process_audio(str(missing), "audio/ogg")

    assert res.type == "audio"
    assert res.caption.startswith("[Audio Error]:")


@pytest.mark.asyncio
async def test_process_audio_uses_saaras_v4(tmp_path):
    ogg = tmp_path / "voice.ogg"
    ogg.write_bytes(b"fake-ogg-bytes")

    with patch.object(
        audio_processor.sarvam_client.speech_to_text,
        "transcribe",
        new=AsyncMock(return_value=_make_response("Kal subah 9 baje remind karna")),
    ) as mock_call:
        res = await audio_processor.process_audio(str(ogg), "audio/ogg; codecs=opus")

    mock_call.assert_awaited_once()
    kwargs = mock_call.await_args.kwargs
    assert kwargs["model"] == "saaras:v4"
    assert kwargs["mode"] == "translit"
    assert kwargs["language_code"] == "unknown"
    assert res.type == "text"
    assert res.path is None
    assert res.caption == "Kal subah 9 baje remind karna"


@pytest.mark.asyncio
async def test_process_audio_empty_transcript(tmp_path):
    ogg = tmp_path / "silence.ogg"
    ogg.write_bytes(b"fake-ogg-bytes")

    with patch.object(
        audio_processor.sarvam_client.speech_to_text,
        "transcribe",
        new=AsyncMock(return_value=_make_response("   ")),
    ):
        res = await audio_processor.process_audio(str(ogg), "audio/ogg")

    assert res.type == "audio"
    assert res.caption.startswith("[Audio Error]:")


@pytest.mark.asyncio
async def test_process_audio_retries_5xx_then_succeeds(tmp_path):
    ogg = tmp_path / "voice.ogg"
    ogg.write_bytes(b"fake-ogg-bytes")

    mock_call = AsyncMock(
        side_effect=[
            ApiError(status_code=503, body="Service Unavailable"),
            _make_response("Save this note"),
        ]
    )

    with (
        patch.object(audio_processor.sarvam_client.speech_to_text, "transcribe", new=mock_call),
        patch.object(audio_processor.asyncio, "sleep", new=AsyncMock()),
    ):
        res = await audio_processor.process_audio(str(ogg), "audio/ogg")

    assert mock_call.await_count == 2
    assert res.type == "text"
    assert res.caption == "Save this note"


@pytest.mark.asyncio
async def test_process_audio_does_not_retry_4xx(tmp_path):
    ogg = tmp_path / "voice.ogg"
    ogg.write_bytes(b"fake-ogg-bytes")

    mock_call = AsyncMock(side_effect=ApiError(status_code=400, body="Bad Request"))

    with patch.object(audio_processor.sarvam_client.speech_to_text, "transcribe", new=mock_call):
        res = await audio_processor.process_audio(str(ogg), "audio/ogg")

    assert mock_call.await_count == 1
    assert res.type == "audio"
    assert res.caption.startswith("[Audio Error]:")
