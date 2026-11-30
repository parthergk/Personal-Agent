import argparse
import logging
import os
import sys

# Allow imports from the project root and avoid db/qdrant_client.py shadowing qdrant_client
_script_dir = os.path.abspath(os.path.dirname(__file__))
_project_root = os.path.abspath(os.path.join(_script_dir, ".."))
sys.path[:] = [_project_root, *(p for p in sys.path if os.path.abspath(p) not in (_script_dir, _project_root))]

from qdrant_client.models import (
    VectorParams,
    Distance,
    PayloadSchemaType,
    PointStruct,
)

from db.qdrant_client import qdrant_client

logger = logging.getLogger(__name__)

COLLECTION_NAME = "memories"
VECTOR_SIZE = 768


def _ensure_payload_indexes():
    # Index user_id to support user-specific memory filtering
    qdrant_client.create_payload_index(
        collection_name=COLLECTION_NAME,
        field_name="user_id",
        field_schema=PayloadSchemaType.INTEGER,
    )

    # Index memory_type to support filtering by memory category
    qdrant_client.create_payload_index(
        collection_name=COLLECTION_NAME,
        field_name="memory_type",
        field_schema=PayloadSchemaType.KEYWORD,
    )


def setup_qdrant():
    # Create the collection only if it doesn't exist
    if not qdrant_client.collection_exists(
        collection_name=COLLECTION_NAME
    ):
        qdrant_client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(
                size=VECTOR_SIZE,
                distance=Distance.COSINE,
            ),
        )
        logger.info("Created Qdrant memories collection (%d dims).", VECTOR_SIZE)
    else:
        info = qdrant_client.get_collection(collection_name=COLLECTION_NAME)
        existing_size = getattr(info.config.params.vectors, "size", None)
        if existing_size and existing_size != VECTOR_SIZE:
            logger.warning(
                "Qdrant collection '%s' has vector size %s, expected %s. "
                "Run 'python db/setup.py --migrate' to re-index existing points.",
                COLLECTION_NAME,
                existing_size,
                VECTOR_SIZE,
            )
            return
        logger.info("Qdrant memories collection already exists.")

    _ensure_payload_indexes()
    logger.info("Qdrant setup completed successfully.")


def migrate_qdrant_collection():
    """
    Re-embeds all points in the existing Qdrant collection using EmbeddingGemma (768 dims)
    before recreating the collection so no payloads are lost on API failure.
    """
    from agent.memory_store import create_embedding, format_document_text

    if not qdrant_client.collection_exists(collection_name=COLLECTION_NAME):
        setup_qdrant()
        return

    info = qdrant_client.get_collection(collection_name=COLLECTION_NAME)
    existing_size = getattr(info.config.params.vectors, "size", None)
    if existing_size == VECTOR_SIZE:
        print(f"Collection '{COLLECTION_NAME}' is already {VECTOR_SIZE} dims. Nothing to migrate.")
        _ensure_payload_indexes()
        return

    # 1. Scroll all existing points and compute new 768-dim vectors before modifying Qdrant
    migrated_points: list[PointStruct] = []
    offset = None
    while True:
        records, offset = qdrant_client.scroll(
            collection_name=COLLECTION_NAME,
            limit=100,
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )
        for rec in records:
            payload = rec.payload or {}
            doc_text = format_document_text(
                payload.get("memory_type", "text"),
                payload.get("metadata"),
            )
            vector = create_embedding(doc_text)
            migrated_points.append(
                PointStruct(id=rec.id, vector=vector, payload=payload)
            )
        if offset is None:
            break

    print(f"Prepared {len(migrated_points)} point(s) with {VECTOR_SIZE}-dim embeddings.")

    # 2. Recreate collection at VECTOR_SIZE=768 and restore payload indexes
    qdrant_client.delete_collection(collection_name=COLLECTION_NAME)
    qdrant_client.create_collection(
        collection_name=COLLECTION_NAME,
        vectors_config=VectorParams(
            size=VECTOR_SIZE,
            distance=Distance.COSINE,
        ),
    )
    _ensure_payload_indexes()

    # 3. Upsert re-embedded points in batches
    batch_size = 100
    for i in range(0, len(migrated_points), batch_size):
        qdrant_client.upsert(
            collection_name=COLLECTION_NAME,
            points=migrated_points[i : i + batch_size],
        )

    print(f"Migrated {len(migrated_points)} point(s) to {VECTOR_SIZE} dims successfully.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Setup or migrate Qdrant memories collection.")
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Re-embed existing memories to 768 dims (EmbeddingGemma) and recreate the collection.",
    )
    args = parser.parse_args()
    if args.migrate:
        migrate_qdrant_collection()
    else:
        setup_qdrant()