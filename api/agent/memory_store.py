import json
import logging
import os
import re
import uuid
from typing import Optional
import httpx
from dotenv import load_dotenv
from db import qdrant_client
from qdrant_client.models import PointStruct, Filter, FieldCondition, MatchValue

load_dotenv()

logger = logging.getLogger(__name__)

api_key = os.getenv("SARVAM_API_KEY")
if not api_key:
    raise RuntimeError("SARVAM_API_KEY is not configured")

SARVAM_EMBEDDINGS_URL = "https://api.sarvam.ai/v2/embeddings"
EMBEDDING_MODEL = "embeddinggemma-2"
EMBEDDING_DIMENSIONS = 768
EMBEDDING_TIMEOUT_SECONDS = 30.0
MIN_UPDATE_SIMILARITY_SCORE = 0.45
AMBIGUITY_SCORE_DELTA = 0.05
_FILE_MEMORY_TYPES = {"image", "audio", "video", "document"}
_QUERY_STOPWORDS = {
    "the", "a", "an", "my", "old", "new", "saved", "memory", "file",
    "note", "link", "photo", "image", "document", "to", "with", "for",
}

_http_client = httpx.Client(
    timeout=EMBEDDING_TIMEOUT_SECONDS,
    headers={
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    },
)


def format_document_text(memory_type: str, metadata: Optional[dict]) -> str:
    """
    Formats a memory record using EmbeddingGemma's document retrieval prefix.
    """
    meta = metadata or {}
    title = (meta.get("title") or "").strip() or "none"
    category = (meta.get("category") or "").strip()
    description = (meta.get("description") or "").strip()
    return f"title: {title} | text: Type: {memory_type}\nCategory: {category}\nDescription: {description}"


def format_query_text(query: str) -> str:
    """
    Formats a search query using EmbeddingGemma's query retrieval prefix.
    """
    return f"task: search result | query: {query}"


def create_embedding(text: str) -> list[float]:
    """
    Generates a 768-dimensional embedding vector via Sarvam AI's /v2/embeddings API.
    """
    response = _http_client.post(
        SARVAM_EMBEDDINGS_URL,
        json={"model": EMBEDDING_MODEL, "input": text},
    )
    response.raise_for_status()
    payload = response.json()
    return payload["data"][0]["embedding"]


def save_memory(user_id: int, memory_type: str, content: str, metadata: dict) -> str:
    """
    Saves a memory point to the 'memories' Qdrant collection for a specific user.
    """
    if not user_id:
        return "Error saving memory: 'user_id' is required."

    try:
        text_to_embed = format_document_text(memory_type, metadata)
        vector = create_embedding(text_to_embed)

        point_id = str(uuid.uuid4())
        qdrant_client.upsert(
            collection_name="memories",
            points=[
                PointStruct(
                    id=point_id,
                    vector=vector,
                    payload={
                        "user_id": user_id,
                        "memory_type": memory_type,
                        "content": content,
                        "metadata": metadata or {}
                    }
                )
            ]
        )
        return f"Successfully saved memory of type '{memory_type}'."
    except Exception as e:
        return f"Error saving memory: {str(e)}"


def _query_user_memories(
    user_id: int,
    query: str,
    memory_type: Optional[str] = None,
    limit: int = 5,
) -> list:
    """
    Queries the 'memories' collection enforcing user isolation and optional memory_type.
    """
    query_vector = create_embedding(format_query_text(query))

    must_conditions = [
        FieldCondition(
            key="user_id",
            match=MatchValue(value=user_id)
        )
    ]
    if memory_type:
        must_conditions.append(
            FieldCondition(
                key="memory_type",
                match=MatchValue(value=memory_type)
            )
        )
    query_filter = Filter(must=must_conditions)

    try:
        search_results = qdrant_client.query_points(
            collection_name="memories",
            query=query_vector,
            query_filter=query_filter,
            limit=limit
        )
        return search_results.points
    except Exception as filter_err:
        logger.warning("Filter query failed: %s. Retrying with post-filtering...", filter_err)
        search_results = qdrant_client.query_points(
            collection_name="memories",
            query=query_vector,
            limit=20
        )
        points = [p for p in search_results.points if (p.payload or {}).get("user_id") == user_id]
        if memory_type:
            points = [p for p in points if (p.payload or {}).get("memory_type") == memory_type]
        return points[:limit]


def _has_keyword_overlap(query: str, payload: dict) -> bool:
    tokens = [
        w for w in re.findall(r"\w+", query.lower())
        if len(w) >= 2 and w not in _QUERY_STOPWORDS
    ]
    if not tokens:
        return False
    meta = payload.get("metadata") or {}
    haystack = " ".join([
        str(meta.get("title") or ""),
        str(meta.get("category") or ""),
        str(meta.get("description") or ""),
    ]).lower()
    return any(tok in haystack for tok in tokens)


def _cleanup_old_upload(old_type: Optional[str], old_content: Optional[str], new_content: str) -> None:
    """
    Deletes an orphaned uploaded file inside api/uploads/ when replaced by a different file/content.
    """
    if old_type not in _FILE_MEMORY_TYPES or not old_content:
        return

    api_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    uploads_dir = os.path.abspath(os.path.join(api_root, "uploads"))

    resolved_old = old_content if os.path.isabs(old_content) else os.path.join(api_root, old_content)
    resolved_old = os.path.abspath(resolved_old)

    resolved_new = new_content if os.path.isabs(new_content) else os.path.join(api_root, new_content)
    resolved_new = os.path.abspath(resolved_new)

    if resolved_old == resolved_new:
        return

    try:
        if os.path.commonpath([uploads_dir, resolved_old]) == uploads_dir and os.path.isfile(resolved_old):
            os.remove(resolved_old)
            logger.info("Removed replaced upload file: %s", resolved_old)
    except (ValueError, OSError) as e:
        logger.warning("Could not remove old upload file %s: %s", resolved_old, e)


def search_memory(user_id: int, query: str, memory_type: Optional[str] = None) -> str:
    """
    Searches the 'memories' collection using vector similarity for a specific user.
    """
    if not user_id:
        return "Error searching memory: 'user_id' is required."

    try:
        points = _query_user_memories(user_id=user_id, query=query, memory_type=memory_type, limit=5)

        matches = []
        for point in points:
            matches.append({
                "score": point.score,
                "memory_type": point.payload.get("memory_type"),
                "content": point.payload.get("content"),
                "metadata": point.payload.get("metadata", {})
            })

        return json.dumps(matches)
    except Exception as e:
        return f"Error searching memory: {str(e)}"


def update_memory(
    user_id: int,
    query: str,
    memory_type: str,
    content: str,
    metadata: Optional[dict] = None,
) -> str:
    """
    Replaces an existing saved memory for `user_id` in place (reusing its Qdrant point ID)
    with updated content, metadata, and embedding vector.
    """
    if not user_id:
        return "Error updating memory: 'user_id' is required."

    clean_query = (query or "").strip()
    if not clean_query:
        return "Error updating memory: 'query' is required."

    if not memory_type or not content:
        return "Error updating memory: 'memory_type' and 'content' are required."

    try:
        points = _query_user_memories(user_id=user_id, query=clean_query, memory_type=None, limit=5)
        relevant = [
            p for p in points
            if (getattr(p, "score", 0.0) or 0.0) >= MIN_UPDATE_SIMILARITY_SCORE
            or _has_keyword_overlap(clean_query, p.payload or {})
        ]

        if not relevant:
            return (
                f"No existing memory matching '{clean_query}' was found. "
                f"Ask the user if they would like to save this as a new {memory_type} memory instead."
            )

        target_point = relevant[0]
        if len(relevant) > 1:
            top_title = ((target_point.payload or {}).get("metadata") or {}).get("title", "").strip().lower()
            exact_matches = [
                p for p in relevant
                if ((p.payload or {}).get("metadata") or {}).get("title", "").strip().lower() == clean_query.lower()
            ]
            if len(exact_matches) == 1:
                target_point = exact_matches[0]
            elif top_title != clean_query.lower():
                top_score = getattr(target_point, "score", 0.0) or 0.0
                close_matches = [
                    p for p in relevant
                    if (top_score - (getattr(p, "score", 0.0) or 0.0)) < AMBIGUITY_SCORE_DELTA
                ]
                if len(close_matches) > 1:
                    options = "\n".join([
                        f"- '{((p.payload or {}).get('metadata') or {}).get('title') or 'Untitled'}' "
                        f"({(p.payload or {}).get('memory_type', 'memory')}): "
                        f"{((p.payload or {}).get('metadata') or {}).get('description', '')}"
                        for p in close_matches[:5]
                    ])
                    return (
                        f"Multiple saved memories match '{clean_query}':\n{options}\n"
                        f"Please ask the user which one they want to replace."
                    )

        old_payload = target_point.payload or {}
        old_type = old_payload.get("memory_type")
        old_content = old_payload.get("content")

        text_to_embed = format_document_text(memory_type, metadata)
        vector = create_embedding(text_to_embed)

        qdrant_client.upsert(
            collection_name="memories",
            points=[
                PointStruct(
                    id=target_point.id,
                    vector=vector,
                    payload={
                        "user_id": user_id,
                        "memory_type": memory_type,
                        "content": content,
                        "metadata": metadata or {},
                    },
                )
            ],
        )

        _cleanup_old_upload(old_type, old_content, content)

        title = (metadata or {}).get("title") or clean_query
        return f"Successfully updated memory '{title}' (type '{memory_type}')."
    except Exception as e:
        return f"Error updating memory: {str(e)}"
