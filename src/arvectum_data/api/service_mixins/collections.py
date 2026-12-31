from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
import hashlib
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Text, case, cast, event, func, select, text
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import defer

from ...acquisition.security import validate_public_url
from ...documents import ingest_bytes, ingest_url
from ...processing import ChunkingConfig
from ...models import ModelRole

from ...storage.postgres import (
    ChunkEmbeddingRow,
    ChunkRow,
    CollectionRow,
    DataRepository,
    DataRecordRow,
    DocumentRow,
    PipelineRunRow,
    ProvenanceRow,
    ResourceRow,
)

from ..ingest_observability import observe_input_size, timed_call
from ..service_support import (
    CollectionNotFound,
    CollectionAccessDenied,
    CollectionGenerationChanged,
    EmbeddingContractMismatch,
    _collection_payload,
)


STRUCTURED_EXPORT_PAGE_SIZE = 100
STRUCTURED_EXPORT_MAX_RESOURCES = 10_000
STRUCTURED_EXPORT_MAX_CHILDREN = 5_000
STRUCTURED_EXPORT_MAX_PAGE_BYTES = 16 * 1024 * 1024
STRUCTURED_EXPORT_MAX_SECONDS = 120
# Conservative pre-transfer budget over full PostgreSQL row JSON, including
# fields omitted from the wire. Final wire-size check remains authoritative.
STRUCTURED_EXPORT_MAX_DB_BYTES = 4 * 1024 * 1024


def _structured_db_bytes(session, model, predicate):
    size = func.octet_length(cast(func.row_to_json(model.__table__.table_valued()), Text))
    return int(session.scalar(select(func.coalesce(func.sum(size), 0)).select_from(model).where(predicate)) or 0)


def _remaining_export_ms(deadline):
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise ValueError("structured export deadline exceeded")
    return remaining


def _structured_wire_bytes(value) -> bytes:
    return json.dumps(
        jsonable_encoder(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def _structured_digest(value) -> str:
    return hashlib.sha256(_structured_wire_bytes(value)).hexdigest()


def _structured_pin(resource) -> dict[str, str]:
    return {"resource_id": resource["resource_id"], "sha256": _structured_digest(resource)}


def _structured_page_ids(
    page: dict[str, Any], *, collection_id: str, offset: int, limit: int,
    expected_total: int | None,
) -> tuple[list[str], int]:
    """Validate the existing internal snapshot projection, not source coverage."""
    if not isinstance(page, dict):
        raise CollectionGenerationChanged(collection_id)
    collection = page.get("collection")
    total = page.get("total_resources")
    resources = page.get("resources")
    if (
        not isinstance(collection, dict)
        or collection.get("collection_id") != collection_id
        or page.get("include_content") is not True
        or type(page.get("offset")) is not int or page["offset"] != offset
        or type(page.get("limit")) is not int or page["limit"] != limit
        or type(total) is not int or not offset <= total <= STRUCTURED_EXPORT_MAX_RESOURCES
        or (expected_total is not None and expected_total != total)
        or not isinstance(resources, list)
        or len(resources) != min(limit, total - offset)
        or page.get("has_more") is not (offset + len(resources) < total)
    ):
        raise CollectionGenerationChanged(collection_id)
    ids = []
    for row in resources:
        rid = row.get("resource_id") if isinstance(row, dict) else None
        if not isinstance(rid, str) or not 1 <= len(rid) <= 64:
            raise CollectionGenerationChanged(collection_id)
        ids.append(rid)
    if len(set(ids)) != len(ids):
        raise CollectionGenerationChanged(collection_id)
    return ids, total


class CollectionServiceMixin:
    def create_collection(
        self,
        *,
        collection_id: str,
        owner: str,
        name: str,
        default_language: str,
        access_policy: Mapping[str, object] | None = None,
        retention_policy: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        with self._require_factory()() as session:
            repo = DataRepository(session)
            existing = session.get(CollectionRow, collection_id)
            if (
                existing is not None
                and not self._embedding_contract_matches(existing)
                and repo.collection_chunk_count(collection_id) > 0
            ):
                raise EmbeddingContractMismatch(
                    f"collection {collection_id!r} already contains indexed chunks with "
                    f"{self._collection_embedding_contract(existing)!r}; "
                    "run /v1/index/rebuild to migrate before changing the active embedding contract"
                )
            row = repo.ensure_collection(
                collection_id,
                owner=owner,
                name=name,
                default_language=default_language,
                embedding_provider=self.embedding_provider.provider_name,
                embedding_model=self.embedding_provider.model_name,
                embedding_dimension=self.embedding_provider.dimension,
                access_policy=None if access_policy is None else dict(access_policy),
                retention_policy=(None if retention_policy is None else dict(retention_policy)),
            )
            session.commit()
            return _collection_payload(row)

    def get_collection(self, collection_id: str) -> dict[str, Any]:
        with self._require_factory()() as session:
            row = session.get(CollectionRow, collection_id)
            if row is None:
                raise CollectionNotFound(collection_id)
            return _collection_payload(row)

    def list_collections(self) -> list[dict[str, Any]]:
        with self._require_factory()() as session:
            rows = session.scalars(
                select(CollectionRow).order_by(CollectionRow.collection_id.asc())
            ).all()
            return [_collection_payload(row) for row in rows]

    def export_collection(
        self,
        collection_id: str,
        *,
        include_content: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._require_factory()() as session:
            collection = session.get(CollectionRow, collection_id)
            if collection is None:
                raise CollectionNotFound(collection_id)

            total_resources = int(
                session.scalar(
                    select(func.count())
                    .select_from(ResourceRow)
                    .where(ResourceRow.collection_id == collection_id)
                )
                or 0
            )
            resources = list(
                session.scalars(
                    select(ResourceRow)
                    .where(ResourceRow.collection_id == collection_id)
                    .order_by(ResourceRow.resource_id.asc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            # Export one page at a time but prefetch its children in batches.
            # The previous N+1 query pattern scaled as 3 queries/resource plus
            # 1 query/document, even for metadata-only exports.
            resource_ids = [item.resource_id for item in resources]
            documents_by_resource: dict[str, list[DocumentRow]] = defaultdict(list)
            chunks_by_document: dict[str, list[ChunkRow]] = defaultdict(list)
            records_by_resource: dict[str, list[DataRecordRow]] = defaultdict(list)
            provenance_by_resource: dict[str, list[ProvenanceRow]] = defaultdict(list)
            if resource_ids:
                documents_query = select(DocumentRow).where(
                    DocumentRow.resource_id.in_(resource_ids)
                ).order_by(DocumentRow.resource_id.asc(), DocumentRow.document_id.asc())
                if not include_content:
                    # Metadata-only export must not fetch unbounded source text.
                    documents_query = documents_query.options(defer(DocumentRow.text))
                documents = session.scalars(documents_query).all()
                for item in documents:
                    documents_by_resource[item.resource_id].append(item)
                if documents:
                    document_ids = [item.document_id for item in documents]
                    chunks_query = select(ChunkRow).where(
                        ChunkRow.document_id.in_(document_ids)
                    ).order_by(ChunkRow.document_id.asc(), ChunkRow.ordinal.asc())
                    if not include_content:
                        chunks_query = chunks_query.options(defer(ChunkRow.text))
                    for item in session.scalars(chunks_query):
                        chunks_by_document[item.document_id].append(item)
                records_query = select(DataRecordRow).where(
                    DataRecordRow.resource_id.in_(resource_ids)
                ).order_by(DataRecordRow.resource_id.asc(), DataRecordRow.record_id.asc())
                if not include_content:
                    records_query = records_query.options(defer(DataRecordRow.data_json))
                for item in session.scalars(records_query):
                    records_by_resource[item.resource_id].append(item)
                for item in session.scalars(
                    select(ProvenanceRow)
                    .where(ProvenanceRow.resource_id.in_(resource_ids))
                    .order_by(ProvenanceRow.resource_id.asc(), ProvenanceRow.provenance_id.asc())
                ):
                    provenance_by_resource[item.resource_id].append(item)

            exported_resources: list[dict[str, Any]] = []
            for resource in resources:
                documents = documents_by_resource[resource.resource_id]
                exported_documents: list[dict[str, Any]] = []
                for document in documents:
                    chunks = chunks_by_document[document.document_id]
                    exported_documents.append(
                        {
                            "document_id": document.document_id,
                            "title": document.title,
                            "text": document.text if include_content else None,
                            "media_type": document.media_type,
                            "content_hash": document.content_hash,
                            "extraction_status": document.extraction_status,
                            "metadata": dict(document.metadata_json or {}),
                            "chunks": [
                                {
                                    "chunk_id": chunk.chunk_id,
                                    "ordinal": chunk.ordinal,
                                    "text": chunk.text if include_content else None,
                                    "content_hash": chunk.content_hash,
                                    "char_start": chunk.char_start,
                                    "char_end": chunk.char_end,
                                    "token_estimate": chunk.token_estimate,
                                    "metadata": dict(chunk.metadata_json or {}),
                                }
                                for chunk in chunks
                            ],
                        }
                    )

                records = records_by_resource[resource.resource_id]
                provenance = provenance_by_resource[resource.resource_id]
                exported_resources.append(
                    {
                        "resource_id": resource.resource_id,
                        "source_type": resource.source_type,
                        "canonical_uri": resource.canonical_uri,
                        "external_id": resource.external_id,
                        "content_hash": resource.content_hash,
                        "status": resource.status,
                        "first_seen_at": resource.first_seen_at,
                        "last_seen_at": resource.last_seen_at,
                        "metadata": dict(resource.metadata_json or {}),
                        "documents": exported_documents,
                        "records": [
                            {
                                "record_id": record.record_id,
                                "document_id": record.document_id,
                                "record_type": record.record_type,
                                "data": dict(record.data_json or {}) if include_content else None,
                                "revision": record.revision,
                                "review_status": record.review_status,
                                "metadata": dict(record.metadata_json or {}),
                            }
                            for record in records
                        ],
                        "provenance": [
                            {
                                "provenance_id": item.provenance_id,
                                "document_id": item.document_id,
                                "chunk_id": item.chunk_id,
                                "record_id": item.record_id,
                                "source_ref": item.source_ref,
                                "metadata": dict(item.metadata_json or {}),
                            }
                            for item in provenance
                        ],
                    }
                )

            return {
                "collection": _collection_payload(collection),
                "include_content": include_content,
                "offset": offset,
                "limit": limit,
                "total_resources": total_resources,
                "has_more": offset + len(resources) < total_resources,
                "resources": exported_resources,
            }

    def _export_page(
        self, session, collection_id, *, include_content=False, offset=0, limit=100,
        consumer=None, resource_ids=None,
    ):
        if consumer is not None:
            # Authorize from a bounded ACL-only projection before sizing or
            # loading the full collection, in the same repeatable-read snapshot.
            acl = session.execute(select(
                CollectionRow.collection_id,
                case(
                    (func.octet_length(cast(CollectionRow.access_policy, Text))
                     <= STRUCTURED_EXPORT_MAX_DB_BYTES, CollectionRow.access_policy),
                    else_=None,
                ).label("access_policy"),
            ).where(CollectionRow.collection_id == collection_id)).one_or_none()
            if acl is None:
                raise CollectionNotFound(collection_id)
            policy = acl.access_policy
            allowed = policy.get("allowed_consumers", []) if isinstance(policy, dict) else []
            if not consumer or not isinstance(allowed, list) or consumer not in allowed:
                raise CollectionAccessDenied(collection_id)
            self._authorize_collection_consumer(acl, consumer, session=session)
            if _structured_db_bytes(
                session, CollectionRow, CollectionRow.collection_id == collection_id
            ) > STRUCTURED_EXPORT_MAX_DB_BYTES:
                raise ValueError("structured export collection byte limit exceeded")
        collection = session.get(CollectionRow, collection_id)
        if collection is None:
            raise CollectionNotFound(collection_id)

        scope = ResourceRow.collection_id == collection_id
        if resource_ids is not None:
            scope = scope & ResourceRow.resource_id.in_(resource_ids)
        total_resources = int(
            session.scalar(
                select(func.count())
                .select_from(ResourceRow)
                .where(scope)
            )
            or 0
        )
        if consumer is not None and total_resources > STRUCTURED_EXPORT_MAX_RESOURCES:
            raise ValueError("structured export resource limit exceeded")
        if consumer is not None:
            selected_ids = list(session.scalars(select(ResourceRow.resource_id).where(scope)
                .order_by(ResourceRow.resource_id.asc()).offset(offset).limit(limit)))
            if selected_ids:
                if session.scalar(select(DocumentRow.document_id).where(
                    DocumentRow.resource_id.in_(selected_ids)
                ).limit(1)) is not None:
                    raise ValueError("structured export requires record-only resources")
                budget = STRUCTURED_EXPORT_MAX_DB_BYTES
                for model in (ResourceRow, DataRecordRow, ProvenanceRow):
                    predicate = model.resource_id.in_(selected_ids)
                    if model is not ResourceRow:
                        count = session.scalar(select(func.count()).select_from(model).where(predicate))
                        if count > STRUCTURED_EXPORT_MAX_CHILDREN:
                            raise ValueError("structured export child limit exceeded")
                    budget -= _structured_db_bytes(session, model, predicate)
                    if budget < 0:
                        raise ValueError("structured export database byte limit exceeded")
        resources = list(session.scalars(select(ResourceRow).where(scope)
            .order_by(ResourceRow.resource_id.asc()).offset(offset).limit(limit)))
        resource_ids = [item.resource_id for item in resources]
        documents_by_resource: dict[str, list[DocumentRow]] = defaultdict(list)
        chunks_by_document: dict[str, list[ChunkRow]] = defaultdict(list)
        records_by_resource: dict[str, list[DataRecordRow]] = defaultdict(list)
        provenance_by_resource: dict[str, list[ProvenanceRow]] = defaultdict(list)
        if resource_ids:
            documents_query = select(DocumentRow).where(
                DocumentRow.resource_id.in_(resource_ids)
            ).order_by(DocumentRow.resource_id.asc(), DocumentRow.document_id.asc())
            if not include_content:
                # Metadata-only export must not fetch unbounded source text.
                documents_query = documents_query.options(defer(DocumentRow.text))
            documents = session.scalars(documents_query).all()
            for item in documents:
                documents_by_resource[item.resource_id].append(item)
            if documents:
                document_ids = [item.document_id for item in documents]
                chunks_query = select(ChunkRow).where(
                    ChunkRow.document_id.in_(document_ids)
                ).order_by(ChunkRow.document_id.asc(), ChunkRow.ordinal.asc())
                if not include_content:
                    chunks_query = chunks_query.options(defer(ChunkRow.text))
                for item in session.scalars(chunks_query):
                    chunks_by_document[item.document_id].append(item)
            records_query = select(DataRecordRow).where(
                DataRecordRow.resource_id.in_(resource_ids)
            ).order_by(DataRecordRow.resource_id.asc(), DataRecordRow.record_id.asc())
            if not include_content:
                records_query = records_query.options(defer(DataRecordRow.data_json))
            for item in session.scalars(records_query):
                records_by_resource[item.resource_id].append(item)
            for item in session.scalars(
                select(ProvenanceRow)
                .where(ProvenanceRow.resource_id.in_(resource_ids))
                .order_by(ProvenanceRow.resource_id.asc(), ProvenanceRow.provenance_id.asc())
            ):
                provenance_by_resource[item.resource_id].append(item)

        exported_resources: list[dict[str, Any]] = []
        for resource in resources:
            documents = documents_by_resource[resource.resource_id]
            exported_documents: list[dict[str, Any]] = []
            for document in documents:
                chunks = chunks_by_document[document.document_id]
                exported_documents.append(
                    {
                        "document_id": document.document_id,
                        "title": document.title,
                        "text": document.text if include_content else None,
                        "media_type": document.media_type,
                        "content_hash": document.content_hash,
                        "extraction_status": document.extraction_status,
                        "metadata": dict(document.metadata_json or {}),
                        "chunks": [
                            {
                                "chunk_id": chunk.chunk_id,
                                "ordinal": chunk.ordinal,
                                "text": chunk.text if include_content else None,
                                "content_hash": chunk.content_hash,
                                "char_start": chunk.char_start,
                                "char_end": chunk.char_end,
                                "token_estimate": chunk.token_estimate,
                                "metadata": dict(chunk.metadata_json or {}),
                            }
                            for chunk in chunks
                        ],
                    }
                )

            records = records_by_resource[resource.resource_id]
            provenance = provenance_by_resource[resource.resource_id]
            exported_resources.append(
                {
                    "resource_id": resource.resource_id,
                    "source_type": resource.source_type,
                    "canonical_uri": resource.canonical_uri,
                    "external_id": resource.external_id,
                    "content_hash": resource.content_hash,
                    "status": resource.status,
                    "first_seen_at": resource.first_seen_at,
                    "last_seen_at": resource.last_seen_at,
                    "metadata": dict(resource.metadata_json or {}),
                    "documents": exported_documents,
                    "records": [
                        {
                            "record_id": record.record_id,
                            "document_id": record.document_id,
                            "record_type": record.record_type,
                            "data": dict(record.data_json or {}) if include_content else None,
                            "revision": record.revision,
                            "review_status": record.review_status,
                            "metadata": dict(record.metadata_json or {}),
                        }
                        for record in records
                    ],
                    "provenance": [
                        {
                            "provenance_id": item.provenance_id,
                            "document_id": item.document_id,
                            "chunk_id": item.chunk_id,
                            "record_id": item.record_id,
                            "source_ref": item.source_ref,
                            "metadata": dict(item.metadata_json or {}),
                        }
                        for item in provenance
                    ],
                }
            )

        return {
            "collection": _collection_payload(collection),
            "include_content": include_content,
            "offset": offset,
            "limit": limit,
            "total_resources": total_resources,
            "has_more": offset + len(resources) < total_resources,
            "resources": exported_resources,
        }

    @contextmanager
    def _structured_export_snapshot(self, deadline):
        with self._require_factory()() as session:
            if session.get_bind().dialect.name != "postgresql":
                raise ValueError("structured export requires PostgreSQL snapshot semantics")
            connection = session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            session.execute(text("SET TRANSACTION READ ONLY"))
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            def remaining_timeout(conn, cursor, statement, parameters, context, executemany):
                # Fixed integer derived only from monotonic time, not request input.
                ms = min(15_000, _remaining_export_ms(deadline))
                cursor.execute(f"SET LOCAL statement_timeout = '{ms}ms'")
            event.listen(connection, "before_cursor_execute", remaining_timeout)
            try:
                _remaining_export_ms(deadline)
                yield session
                _remaining_export_ms(deadline)
            finally:
                event.remove(connection, "before_cursor_execute", remaining_timeout)

    def structured_export_manifest(self, collection_id: str, *, consumer: str) -> dict[str, Any]:
        pins = []
        seen_ids: set[str] = set()
        expected_total = None
        deadline = time.monotonic() + STRUCTURED_EXPORT_MAX_SECONDS
        offset = 0
        with self._structured_export_snapshot(deadline) as session:
            while True:
                if time.monotonic() > deadline:
                    raise ValueError("structured export deadline exceeded")
                page = self._export_page(
                    session, collection_id, consumer=consumer, include_content=True,
                    offset=offset, limit=STRUCTURED_EXPORT_PAGE_SIZE,
                )
                _remaining_export_ms(deadline)
                page_ids, expected_total = _structured_page_ids(
                    page, collection_id=collection_id, offset=offset,
                    limit=STRUCTURED_EXPORT_PAGE_SIZE, expected_total=expected_total,
                )
                if seen_ids.intersection(page_ids):
                    raise CollectionGenerationChanged(collection_id)
                seen_ids.update(page_ids)
                encoded = _structured_wire_bytes(page["resources"])
                if len(encoded) > STRUCTURED_EXPORT_MAX_PAGE_BYTES:
                    raise ValueError("structured export page limit exceeded")
                pins.extend(_structured_pin(resource) for resource in page["resources"])
                _remaining_export_ms(deadline)
                offset += len(page["resources"])
                if not page["has_more"]:
                    break
                if not page["resources"]:
                    raise CollectionGenerationChanged(collection_id)
            if offset != expected_total or len(seen_ids) != expected_total or time.monotonic() > deadline:
                raise CollectionGenerationChanged(collection_id)
        value = {
            "schema": "structured_collection_generation_v1",
            "collection_id": collection_id,
            "resources": pins,
        }
        result = {**value, "generation": _structured_digest(value)}
        _remaining_export_ms(deadline)
        return result

    def structured_export_batch(self, collection_id: str, *, consumer: str, pins) -> dict[str, Any]:
        ids = [pin["resource_id"] for pin in pins]
        if not 1 <= len(ids) <= 100 or len(set(ids)) != len(ids):
            raise ValueError("invalid structured export selection")
        deadline = time.monotonic() + STRUCTURED_EXPORT_MAX_SECONDS
        with self._structured_export_snapshot(deadline) as session:
            page = self._export_page(
                session, collection_id, consumer=consumer, include_content=True,
                offset=0, limit=len(ids), resource_ids=ids,
            )
            _remaining_export_ms(deadline)
            _structured_page_ids(
                page, collection_id=collection_id, offset=0,
                limit=len(ids), expected_total=len(ids),
            )
            data = _structured_wire_bytes(page["resources"])
            if len(data) > STRUCTURED_EXPORT_MAX_PAGE_BYTES:
                raise ValueError("structured export page limit exceeded")
            rows = json.loads(data)
            if [_structured_pin(row) for row in rows] != pins:
                raise CollectionGenerationChanged(collection_id)
        _remaining_export_ms(deadline)
        return {"collection_id": collection_id, "resources": rows}

    def prune_collection_retention(
        self,
        collection_id: str,
        *,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        with self._require_factory()() as session:
            collection = session.get(CollectionRow, collection_id)
            if collection is None:
                raise CollectionNotFound(collection_id)
            policy = dict(collection.retention_policy or {})
            raw_days = policy.get("max_age_days")
            if raw_days is None:
                raise ValueError("collection retention max_age_days is not configured")
            max_age_days = int(raw_days)
            if max_age_days < 1:
                raise ValueError("collection retention max_age_days must be positive")
            cutoff = datetime.now(UTC) - timedelta(days=max_age_days)
            resources = list(
                session.scalars(
                    select(ResourceRow)
                    .where(
                        ResourceRow.collection_id == collection_id,
                        ResourceRow.last_seen_at < cutoff,
                    )
                    .order_by(ResourceRow.resource_id.asc())
                )
            )
            if not dry_run:
                for resource in resources:
                    session.delete(resource)
                session.commit()
            return {
                "collection_id": collection_id,
                "dry_run": dry_run,
                "max_age_days": max_age_days,
                "cutoff_at": cutoff,
                "matched_resources": len(resources),
                "deleted_resources": 0 if dry_run else len(resources),
            }

    def delete_collection(
        self,
        collection_id: str,
        *,
        confirm: bool = False,
    ) -> dict[str, Any]:
        counts = self.collection_stats(collection_id)
        owned_counts = {
            key: int(counts[key]) for key in ("resources", "documents", "chunks", "embeddings")
        }
        if not confirm:
            return {
                "collection_id": collection_id,
                "confirmed": False,
                "deleted": False,
                "counts": owned_counts,
            }
        with self._require_factory()() as session:
            collection = session.get(CollectionRow, collection_id)
            if collection is None:
                raise CollectionNotFound(collection_id)
            session.delete(collection)
            session.commit()
        return {
            "collection_id": collection_id,
            "confirmed": True,
            "deleted": True,
            "counts": owned_counts,
        }

    def collection_stats(self, collection_id: str) -> dict[str, Any]:
        with self._require_factory()() as session:
            if session.get(CollectionRow, collection_id) is None:
                raise CollectionNotFound(collection_id)

            resource_ids = select(ResourceRow.resource_id).where(
                ResourceRow.collection_id == collection_id
            )
            document_ids = select(DocumentRow.document_id).where(
                DocumentRow.resource_id.in_(resource_ids)
            )
            chunk_ids = select(ChunkRow.chunk_id).where(ChunkRow.document_id.in_(document_ids))

            resources = (
                session.scalar(
                    select(func.count())
                    .select_from(ResourceRow)
                    .where(ResourceRow.collection_id == collection_id)
                )
                or 0
            )
            documents = (
                session.scalar(
                    select(func.count())
                    .select_from(DocumentRow)
                    .where(DocumentRow.resource_id.in_(resource_ids))
                )
                or 0
            )
            chunks = (
                session.scalar(
                    select(func.count())
                    .select_from(ChunkRow)
                    .where(ChunkRow.document_id.in_(document_ids))
                )
                or 0
            )
            embeddings = (
                session.scalar(
                    select(func.count())
                    .select_from(ChunkEmbeddingRow)
                    .where(ChunkEmbeddingRow.chunk_id.in_(chunk_ids))
                )
                or 0
            )
            first_seen_at = session.scalar(
                select(func.min(ResourceRow.first_seen_at)).where(
                    ResourceRow.collection_id == collection_id
                )
            )
            last_seen_at = session.scalar(
                select(func.max(ResourceRow.last_seen_at)).where(
                    ResourceRow.collection_id == collection_id
                )
            )
            latest_embedding_at = session.scalar(
                select(func.max(ChunkEmbeddingRow.created_at)).where(
                    ChunkEmbeddingRow.chunk_id.in_(chunk_ids)
                )
            )
            latest_reindex_completed_at = session.scalar(
                select(func.max(PipelineRunRow.completed_at)).where(
                    PipelineRunRow.collection_id == collection_id,
                    PipelineRunRow.run_type == "reindex",
                    PipelineRunRow.status == "completed",
                )
            )
            collection = session.get(CollectionRow, collection_id)
            return {
                "collection_id": collection_id,
                "resources": int(resources),
                "documents": int(documents),
                "chunks": int(chunks),
                "embeddings": int(embeddings),
                "first_seen_at": first_seen_at,
                "last_seen_at": last_seen_at,
                "latest_embedding_at": latest_embedding_at,
                "latest_reindex_completed_at": latest_reindex_completed_at,
                "active_index_revision": (collection.active_index_revision if collection else None),
            }

    def process_document_bytes(
        self,
        *,
        collection_id: str,
        filename: str,
        content: bytes,
        title: str | None = None,
        canonical_uri: str | None = None,
        chunk_size_chars: int = 1500,
        overlap_chars: int = 200,
        min_chunk_chars: int = 120,
        max_chars: int = 2_000_000,
    ) -> dict[str, Any]:
        result = ingest_bytes(
            content,
            filename=filename,
            collection_id=collection_id,
            canonical_uri=canonical_uri or f"upload://{filename}",
            title=title or filename,
            chunking=ChunkingConfig(
                chunk_size_chars=max(1, int(chunk_size_chars)),
                overlap_chars=max(0, int(overlap_chars)),
                min_chunk_chars=max(1, int(min_chunk_chars)),
            ),
            max_chars=max(1, int(max_chars)),
            ocr_provider=self.ocr_provider,
            vision_provider=self.model_router.provider(ModelRole.VISION),
        )
        processing_metadata = dict(result.document.metadata or {})
        return {
            "collection_id": result.resource.collection_id,
            "resource_id": result.resource.resource_id,
            "document_id": result.document.document_id,
            "canonical_uri": result.resource.canonical_uri,
            "title": result.document.title,
            "media_type": result.document.media_type,
            "extraction_status": result.document.extraction_status,
            "metadata": processing_metadata,
            "text": result.document.text,
            "chunks": [
                {
                    "chunk_id": chunk.chunk_id,
                    "ordinal": chunk.ordinal,
                    "text": chunk.text,
                    "content_hash": chunk.content_hash,
                    "char_start": chunk.char_start,
                    "char_end": chunk.char_end,
                    "token_estimate": chunk.token_estimate,
                }
                for chunk in result.chunks
            ],
        }

    def ingest_document_bytes(
        self,
        *,
        collection_id: str,
        filename: str,
        content: bytes,
        title: str | None = None,
        canonical_uri: str | None = None,
        pre_chunked: bool = False,
    ) -> dict[str, Any]:
        observe_input_size(len(content))
        result = timed_call(
            "prepare", ingest_bytes,
            content,
            filename=filename,
            collection_id=collection_id,
            canonical_uri=canonical_uri or f"upload://{filename}",
            title=title or filename,
            pre_chunked=pre_chunked,
            ocr_provider=self.ocr_provider,
            vision_provider=self.model_router.provider(ModelRole.VISION),
        )
        return self._persist_and_index(result)

    def ingest_url(
        self,
        *,
        collection_id: str,
        url: str,
        title: str | None = None,
    ) -> dict[str, Any]:
        if not self.settings.allow_private_fetches:
            validate_public_url(url)
        result = timed_call(
            "prepare", ingest_url,
            url,
            collection_id=collection_id,
            title=title,
            acquisition=self.acquisition,
        )
        return self._persist_and_index(result)
