import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from agent import memory_store


def _make_http_response(embedding: list[float]):
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {
        "object": "list",
        "data": [{"object": "embedding", "index": 0, "embedding": embedding}],
        "model": "embeddinggemma-2",
    }
    return resp


def test_format_document_text_with_and_without_title():
    with_title = memory_store.format_document_text(
        "note",
        {"title": "WiFi", "category": "Home", "description": "Guest password"},
    )
    assert with_title == "title: WiFi | text: Type: note\nCategory: Home\nDescription: Guest password"

    without_title = memory_store.format_document_text("text", {"description": "Plain note"})
    assert without_title.startswith("title: none | text: Type: text")


def test_format_query_text():
    assert memory_store.format_query_text("wifi password") == "task: search result | query: wifi password"


def test_save_memory_uses_embeddinggemma_and_upserts():
    fake_vector = [0.1] * 768
    mock_post = MagicMock(return_value=_make_http_response(fake_vector))
    mock_upsert = MagicMock()

    with (
        patch.object(memory_store._http_client, "post", new=mock_post),
        patch.object(memory_store.qdrant_client, "upsert", new=mock_upsert),
    ):
        result = memory_store.save_memory(
            user_id=42,
            memory_type="text",
            content="Meet Rahul at 5 PM",
            metadata={"title": "Rahul meeting", "category": "Work", "description": "Evening sync"},
        )

    assert result == "Successfully saved memory of type 'text'."
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args.kwargs
    assert call_kwargs["json"]["model"] == "embeddinggemma-2"
    assert call_kwargs["json"]["input"].startswith("title: Rahul meeting | text: Type: text")

    mock_upsert.assert_called_once()
    point = mock_upsert.call_args.kwargs["points"][0]
    assert len(point.vector) == 768
    assert point.payload["user_id"] == 42
    assert point.payload["content"] == "Meet Rahul at 5 PM"


def test_search_memory_uses_query_prefix_and_user_filter():
    fake_vector = [0.2] * 768
    mock_post = MagicMock(return_value=_make_http_response(fake_vector))
    fake_point = SimpleNamespace(
        score=0.91,
        payload={
            "memory_type": "text",
            "content": "Meet Rahul at 5 PM",
            "metadata": {"title": "Rahul meeting"},
        },
    )
    mock_query = MagicMock(return_value=SimpleNamespace(points=[fake_point]))

    with (
        patch.object(memory_store._http_client, "post", new=mock_post),
        patch.object(memory_store.qdrant_client, "query_points", new=mock_query),
    ):
        raw = memory_store.search_memory(user_id=42, query="rahul meeting", memory_type="text")

    mock_post.assert_called_once()
    assert mock_post.call_args.kwargs["json"]["model"] == "embeddinggemma-2"
    assert mock_post.call_args.kwargs["json"]["input"] == "task: search result | query: rahul meeting"

    query_filter = mock_query.call_args.kwargs["query_filter"]
    assert len(query_filter.must) == 2
    assert query_filter.must[0].key == "user_id"
    assert query_filter.must[0].match.value == 42
    assert query_filter.must[1].key == "memory_type"
    assert query_filter.must[1].match.value == "text"

    parsed = json.loads(raw)
    assert len(parsed) == 1
    assert parsed[0]["content"] == "Meet Rahul at 5 PM"


def test_save_and_search_require_user_id():
    assert memory_store.save_memory(0, "text", "hi", {}) == "Error saving memory: 'user_id' is required."
    assert memory_store.search_memory(0, "hi") == "Error searching memory: 'user_id' is required."
