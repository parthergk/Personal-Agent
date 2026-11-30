import json
import logging
import os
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


def search_memory(user_id: int, query: str, memory_type: Optional[str] = None) -> str:
    """
    Searches the 'memories' collection using vector similarity for a specific user.
    """
    if not user_id:
        return "Error searching memory: 'user_id' is required."

    try:
        print("Search tool call")
        query_vector = create_embedding(format_query_text(query))

        # Build filter enforcing user isolation and optional memory_type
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
                limit=5
            )
            points = search_results.points
        except Exception as filter_err:
            # Fallback to post-filtering if index filter fails
            logger.warning("Filter query failed: %s. Retrying with post-filtering...", filter_err)
            search_results = qdrant_client.query_points(
                collection_name="memories",
                query=query_vector,
                limit=20
            )
            points = [p for p in search_results.points if p.payload.get("user_id") == user_id]
            if memory_type:
                points = [p for p in points if p.payload.get("memory_type") == memory_type]
            points = points[:5]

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
