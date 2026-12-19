import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from agent import core, memory_store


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


def test_update_memory_replaces_existing_point_and_cleans_old_upload(tmp_path, monkeypatch):
    fake_api_root = tmp_path / "api"
    uploads_dir = fake_api_root / "uploads"
    uploads_dir.mkdir(parents=True)
    old_file = uploads_dir / "old_resume.pdf"
    new_file = uploads_dir / "new_resume.pdf"
    old_file.write_bytes(b"old-pdf")
    new_file.write_bytes(b"new-pdf")

    monkeypatch.setattr(memory_store, "__file__", str(fake_api_root / "agent" / "memory_store.py"))

    existing_point = SimpleNamespace(
        id="point-uuid-123",
        score=0.88,
        payload={
            "user_id": 42,
            "memory_type": "document",
            "content": str(old_file),
            "metadata": {"title": "My Resume", "category": "Career", "description": "Old 2025 resume PDF"},
        },
    )
    mock_post = MagicMock(return_value=_make_http_response([0.3] * 768))
    mock_query = MagicMock(return_value=SimpleNamespace(points=[existing_point]))
    mock_upsert = MagicMock()

    with (
        patch.object(memory_store._http_client, "post", new=mock_post),
        patch.object(memory_store.qdrant_client, "query_points", new=mock_query),
        patch.object(memory_store.qdrant_client, "upsert", new=mock_upsert),
    ):
        res = memory_store.update_memory(
            user_id=42,
            query="resume",
            memory_type="document",
            content=str(new_file),
            metadata={"title": "My Resume 2026", "category": "Career", "description": "Updated 2026 resume PDF"},
        )

    assert res == "Successfully updated memory 'My Resume 2026' (type 'document')."
    mock_upsert.assert_called_once()
    upserted = mock_upsert.call_args.kwargs["points"][0]
    assert upserted.id == "point-uuid-123"
    assert upserted.payload["content"] == str(new_file)
    assert upserted.payload["metadata"]["title"] == "My Resume 2026"
    assert not old_file.exists()
    assert new_file.exists()


def test_update_memory_no_good_match_asks_user_instead_of_overwriting():
    unrelated_point = SimpleNamespace(
        id="point-unrelated",
        score=0.22,
        payload={
            "user_id": 42,
            "memory_type": "text",
            "content": "Milk and eggs",
            "metadata": {"title": "Grocery list", "category": "Shopping", "description": "Daily groceries"},
        },
    )
    mock_post = MagicMock(return_value=_make_http_response([0.4] * 768))
    mock_query = MagicMock(return_value=SimpleNamespace(points=[unrelated_point]))
    mock_upsert = MagicMock()

    with (
        patch.object(memory_store._http_client, "post", new=mock_post),
        patch.object(memory_store.qdrant_client, "query_points", new=mock_query),
        patch.object(memory_store.qdrant_client, "upsert", new=mock_upsert),
    ):
        res = memory_store.update_memory(
            user_id=42,
            query="passport photo",
            memory_type="image",
            content="uploads/passport.jpg",
            metadata={"title": "Passport Photo", "category": "ID", "description": "Front passport photo"},
        )

    mock_upsert.assert_not_called()
    assert "No existing memory matching 'passport photo' was found." in res
    assert "save this as a new image memory" in res


def test_update_memory_ambiguous_matches_asks_clarification():
    p1 = SimpleNamespace(
        id="uuid-1",
        score=0.81,
        payload={
            "user_id": 42,
            "memory_type": "document",
            "content": "uploads/swe_resume.pdf",
            "metadata": {"title": "Software Engineer Resume", "category": "Career", "description": "SWE CV"},
        },
    )
    p2 = SimpleNamespace(
        id="uuid-2",
        score=0.79,
        payload={
            "user_id": 42,
            "memory_type": "document",
            "content": "uploads/ml_resume.pdf",
            "metadata": {"title": "ML Engineer Resume", "category": "Career", "description": "ML CV"},
        },
    )
    mock_post = MagicMock(return_value=_make_http_response([0.5] * 768))
    mock_query = MagicMock(return_value=SimpleNamespace(points=[p1, p2]))
    mock_upsert = MagicMock()

    with (
        patch.object(memory_store._http_client, "post", new=mock_post),
        patch.object(memory_store.qdrant_client, "query_points", new=mock_query),
        patch.object(memory_store.qdrant_client, "upsert", new=mock_upsert),
    ):
        res = memory_store.update_memory(
            user_id=42,
            query="resume",
            memory_type="document",
            content="uploads/new_resume.pdf",
            metadata={"title": "New Resume", "category": "Career", "description": "Updated CV"},
        )

    mock_upsert.assert_not_called()
    assert "Multiple saved memories match 'resume':" in res
    assert "Software Engineer Resume" in res
    assert "ML Engineer Resume" in res
    assert "uuid-1" not in res
    assert "uploads/" not in res


def test_update_memory_validation_and_core_dispatch():
    assert memory_store.update_memory(0, "resume", "document", "a.pdf", {}) == "Error updating memory: 'user_id' is required."
    assert memory_store.update_memory(1, "  ", "document", "a.pdf", {}) == "Error updating memory: 'query' is required."

    with patch.object(core, "update_memory", return_value="Successfully updated memory 'Resume'.") as mock_upd:
        out = core._run_tool(
            "update_memory",
            {
                "query": "resume",
                "memory_type": "document",
                "content": "uploads/new_resume.pdf",
                "metadata": {"title": "Resume", "category": "Career", "description": "New CV"},
            },
            user_id=7,
        )

    mock_upd.assert_called_once_with(
        user_id=7,
        query="resume",
        memory_type="document",
        content="uploads/new_resume.pdf",
        metadata={"title": "Resume", "category": "Career", "description": "New CV"},
    )
    assert out == "Successfully updated memory 'Resume'."
