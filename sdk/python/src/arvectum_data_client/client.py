from __future__ import annotations

from typing import Any, Self, cast
import hashlib
import json
import re
from urllib.parse import quote

import httpx

from .models import (
    AsyncIngestJobReceipt,
    Collection,
    CollectionStats,
    ConsumerContract,
    ConnectorCredential,
    DiscoveryResponse,
    Entity,
    EntityAliasInput,
    EntityRelation,
    EntityResolveResponse,
    IngestResult,
    ProcessedDocument,
    SearchHit,
    SearchProfile,
    SearchResponse,
)


class DataPlatformError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        method: str | None = None,
        path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.method = method
        self.path = path

    @property
    def retryable(self) -> bool:
        """Whether retry/backoff can reasonably resolve this error."""
        return isinstance(self, (DataPlatformUnavailableError, DataPlatformRateLimitError))


class DataPlatformUnavailableError(DataPlatformError):
    """Network failure or temporarily unavailable server (502/503/504)."""


class DataPlatformAuthenticationError(DataPlatformError):
    """Invalid or missing consumer/internal credentials (401/403)."""


class DataPlatformRateLimitError(DataPlatformError):
    """Request throttled by tenant quota (429); retry only after backoff."""


class DataPlatformConflictError(DataPlatformError):
    """Request conflicts with current platform state (409)."""


def _structured_digest(value: Any) -> str:
    try:
        data = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return hashlib.sha256(data).hexdigest()
    except (TypeError, ValueError, UnicodeError) as exc:
        raise DataPlatformError("invalid structured JSON") from exc


def _structured_path(collection_id: str, suffix: str) -> str:
    if not isinstance(collection_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", collection_id
    ):
        raise ValueError("invalid collection ID")
    return f"/v1/consumer/collections/{quote(collection_id, safe='')}/export/{suffix}"


def _validate_structured_pins(pins: Any, maximum: int) -> None:
    if not isinstance(pins, list) or len(pins) > maximum:
        raise DataPlatformError("invalid structured pin count")
    ids = []
    for pin in pins:
        if not isinstance(pin, dict) or set(pin) != {"resource_id", "sha256"}:
            raise DataPlatformError("invalid structured pin")
        rid, digest = pin["resource_id"], pin["sha256"]
        if (
            not isinstance(rid, str)
            or not 1 <= len(rid) <= 64
            or not isinstance(digest, str)
            or not re.fullmatch("[0-9a-f]{64}", digest)
        ):
            raise DataPlatformError("invalid structured pin")
        ids.append(rid)
    if len(set(ids)) != len(ids):
        raise DataPlatformError("duplicate structured pins")


def _document_metadata(collection_id: str, title: str, canonical_uri: str, *,
                       canonical_uri_first: bool = False) -> dict[str, str]:
    # Retain the established multipart field order for each API route.
    if canonical_uri_first:
        return {"collection_id": collection_id, "canonical_uri": canonical_uri, "title": title}
    return {"collection_id": collection_id, "title": title, "canonical_uri": canonical_uri}


def _ingest_document_metadata(collection_id: str, title: str, canonical_uri: str,
                              pre_chunked: bool, *, canonical_uri_first: bool = False) -> dict[str, str]:
    return {
        **_document_metadata(collection_id, title, canonical_uri,
                             canonical_uri_first=canonical_uri_first),
        "pre_chunked": "true" if pre_chunked else "false",
    }


class DataPlatformClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        timeout_seconds: int | float = 30,
        consumer: str = "",
        consumer_key: str = "",
        client: httpx.Client | None = None,
    ) -> None:
        normalized = base_url.rstrip("/")
        if not normalized:
            raise ValueError("Data Platform base URL must not be blank")
        headers = {"X-Arvectum-Key": api_key} if api_key else {}
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=normalized,
            timeout=timeout_seconds,
            headers=headers,
        )
        self._consumer = consumer.strip()
        self._consumer_key = consumer_key

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _error(
        self,
        response: httpx.Response,
        method: str,
        path: str,
    ) -> DataPlatformError:
        detail = response.text.strip()[:500]
        error_type: type[DataPlatformError] = {
            401: DataPlatformAuthenticationError,
            403: DataPlatformAuthenticationError,
            409: DataPlatformConflictError,
            429: DataPlatformRateLimitError,
            502: DataPlatformUnavailableError,
            503: DataPlatformUnavailableError,
            504: DataPlatformUnavailableError,
        }.get(response.status_code, DataPlatformError)
        return error_type(
            f"Data Platform {method} {path} returned HTTP {response.status_code}: {detail}",
            status_code=response.status_code,
            method=method,
            path=path,
        )

    def _raw_request(self, method: str, path: str, **kwargs) -> httpx.Response:
        """Single transport boundary shared by normal and 404-aware requests."""
        try:
            return self._client.request(method, path, **kwargs)
        except httpx.RequestError as exc:
            raise DataPlatformUnavailableError(
                f"Data Platform request failed: {exc}",
                method=method,
                path=path,
            ) from exc

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        response = self._raw_request(method, path, **kwargs)
        if response.status_code >= 400:
            raise self._error(response, method, path)
        return response

    def request_json(self, method: str, path: str, **kwargs) -> Any:
        return self._request(method, path, **kwargs).json()

    def _consumer_headers_required(self) -> dict[str, str]:
        if not self._consumer or not self._consumer_key:
            raise DataPlatformError(
                "consumer credentials are required for this Data Platform operation"
            )
        return {
            "X-Arvectum-Consumer": self._consumer,
            "X-Arvectum-Consumer-Key": self._consumer_key,
        }

    def health(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.request_json("GET", "/health"))

    def contract(self) -> ConsumerContract:
        headers = self._consumer_headers_required() if self._consumer and self._consumer_key else {}
        return cast(ConsumerContract, self.request_json("GET", "/v1/contract", headers=headers))

    def require_contract(self, major: int = 1) -> ConsumerContract:
        contract = self.contract()
        try:
            actual_major = int(str(contract["version"]).split(".", 1)[0])
        except (KeyError, TypeError, ValueError) as exc:
            raise DataPlatformError("Data Platform returned invalid consumer contract") from exc
        if actual_major != major:
            raise DataPlatformError(
                "Incompatible Data Platform consumer contract: "
                f"required major {major}, server reports {contract['version']}"
            )
        return contract

    def ensure_collection(
        self,
        *,
        collection_id: str,
        name: str,
        owner: str,
        default_language: str = "russian",
        access_policy: dict[str, Any] | None = None,
    ) -> Collection:
        path = f"/v1/collections/{collection_id}"
        response = self._raw_request("GET", path)
        if response.status_code == 200:
            return cast(Collection, response.json())
        if response.status_code != 404:
            raise self._error(response, "GET", path)
        payload: dict[str, Any] = {
            "collection_id": collection_id,
            "owner": owner,
            "name": name,
            "default_language": default_language,
        }
        if access_policy is not None:
            payload["access_policy"] = access_policy
        return cast(
            Collection,
            self.request_json("POST", "/v1/collections", json=payload),
        )

    def collection_exists(self, collection_id: str) -> bool:
        path = f"/v1/collections/{collection_id}"
        response = self._raw_request("GET", path)
        if response.status_code == 200:
            return True
        if response.status_code == 404:
            return False
        raise self._error(response, "GET", path)

    def structured_export_manifest(self, collection_id: str) -> dict[str, Any]:
        """Return verified manifest, not a claim that the complete export has been received."""
        result = self.request_json(
            "GET",
            _structured_path(collection_id, "manifest"),
            headers=self._consumer_headers_required(),
        )
        if (
            not isinstance(result, dict)
            or set(result) != {"schema", "collection_id", "generation", "resources"}
            or result["schema"] != "structured_collection_generation_v1"
            or result["collection_id"] != collection_id
        ):
            raise DataPlatformError("invalid generation manifest")
        _validate_structured_pins(result["resources"], 10_000)
        if result["generation"] != _structured_digest(
            {k: v for k, v in result.items() if k != "generation"}
        ):
            raise DataPlatformError("generation digest mismatch")
        return result

    def structured_export_batch(
        self, collection_id: str, pins: list[dict[str, str]]
    ) -> list[dict[str, Any]]:
        """Read a bounded batch in manifest order; verify identity and digest before returning rows."""
        _validate_structured_pins(pins, 100)
        if not pins:
            raise ValueError("empty batch")
        expected = [dict(pin) for pin in pins]
        result = self.request_json(
            "POST",
            _structured_path(collection_id, "batch"),
            headers=self._consumer_headers_required(),
            json={"resources": expected},
        )
        if (
            not isinstance(result, dict)
            or set(result) != {"collection_id", "resources"}
            or result["collection_id"] != collection_id
            or not isinstance(result["resources"], list)
        ):
            raise DataPlatformError("invalid batch response")
        rows = result["resources"]
        if len(rows) != len(expected) or any(
            not isinstance(row, dict)
            or row.get("resource_id") != pin["resource_id"]
            or _structured_digest(row) != pin["sha256"]
            for row, pin in zip(rows, expected)
        ):
            raise DataPlatformError("batch integrity mismatch")
        return rows

    def collection_stats(self, collection_id: str) -> CollectionStats:
        return cast(
            CollectionStats,
            self.request_json(
                "GET",
                f"/v1/collections/{collection_id}/stats",
            ),
        )

    def process_document(
        self,
        *,
        collection_id: str,
        canonical_uri: str,
        title: str,
        content: bytes,
        filename: str,
        content_type: str = "application/octet-stream",
        chunk_size_chars: int = 1500,
        overlap_chars: int = 200,
        min_chunk_chars: int = 120,
        max_chars: int = 2_000_000,
    ) -> ProcessedDocument:
        return cast(
            ProcessedDocument,
            self.request_json(
                "POST",
                "/v1/process/document",
                data={
                    **_document_metadata(collection_id, title, canonical_uri),
                    "chunk_size_chars": str(chunk_size_chars),
                    "overlap_chars": str(overlap_chars),
                    "min_chunk_chars": str(min_chunk_chars),
                    "max_chars": str(max_chars),
                },
                files={"file": (filename, content, content_type)},
            ),
        )

    def ingest_document_bytes(
        self,
        *,
        collection_id: str,
        canonical_uri: str,
        title: str,
        content: bytes,
        filename: str,
        content_type: str = "application/octet-stream",
        pre_chunked: bool = False,
    ) -> IngestResult:
        return cast(
            IngestResult,
            self.request_json(
                "POST",
                "/v1/ingest/document",
                data=_ingest_document_metadata(collection_id, title, canonical_uri, pre_chunked),
                files={"file": (filename, content, content_type)},
            ),
        )

    def ingest_document(
        self,
        *,
        collection_id: str,
        canonical_uri: str,
        title: str,
        text: str,
        filename: str,
        pre_chunked: bool = True,
    ) -> IngestResult:
        return self.ingest_document_bytes(
            collection_id=collection_id,
            canonical_uri=canonical_uri,
            title=title,
            content=text.encode("utf-8"),
            filename=filename,
            content_type="text/plain",
            pre_chunked=pre_chunked,
        )

    def enqueue_ingest_document_bytes(
        self,
        *,
        collection_id: str,
        canonical_uri: str,
        title: str,
        content: bytes,
        filename: str,
        idempotency_key: str,
        content_type: str = "application/octet-stream",
        pre_chunked: bool = False,
    ) -> AsyncIngestJobReceipt:
        """Opt-in durable enqueue: a 202 receipt is NOT searchable completion."""
        if not idempotency_key or not (8 <= len(idempotency_key) <= 128):
            raise ValueError("idempotency_key must be 8..128 characters")
        path = "/v1/ingest/jobs"
        response = self._request(
            "POST",
            path,
            headers={"Idempotency-Key": idempotency_key},
            data=_ingest_document_metadata(
                collection_id, title, canonical_uri, pre_chunked, canonical_uri_first=True
            ),
            files={"file": (filename, content, content_type)},
        )
        if response.status_code != 202:
            raise DataPlatformError(
                "Data Platform did not acknowledge durable queue admission",
                status_code=response.status_code,
                method="POST",
                path=path,
            )
        payload = response.json()
        if (
            not isinstance(payload, dict)
            or payload.get("collection_id") != collection_id
            or not isinstance(payload.get("job_id"), str)
            or payload.get("status") not in ("queued", "running", "completed")
        ):
            raise DataPlatformError("Invalid durable ingestion receipt")
        return cast(AsyncIngestJobReceipt, payload)

    def get_ingest_job(
        self,
        *,
        collection_id: str,
        job_id: str,
    ) -> AsyncIngestJobReceipt:
        """Poll a committed job; don't mark data indexed until status=completed."""
        return cast(
            AsyncIngestJobReceipt,
            self.request_json(
                "GET",
                f"/v1/ingest/jobs/{job_id}",
                params={"collection_id": collection_id},
            ),
        )

    def cancel_queued_ingest_job(
        self,
        *,
        collection_id: str,
        job_id: str,
    ) -> AsyncIngestJobReceipt:
        """Only queued jobs can be cancelled. Running jobs reject with 409."""
        return cast(
            AsyncIngestJobReceipt,
            self.request_json(
                "DELETE",
                f"/v1/ingest/jobs/{job_id}",
                params={"collection_id": collection_id},
            ),
        )

    def async_ingest_metrics(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.request_json("GET", "/v1/support/ingest-jobs"))

    def ingest_url(
        self,
        *,
        collection_id: str,
        url: str,
        title: str | None = None,
    ) -> IngestResult:
        payload: dict[str, Any] = {
            "collection_id": collection_id,
            "url": url,
        }
        if title is not None:
            payload["title"] = title
        return cast(
            IngestResult,
            self.request_json("POST", "/v1/ingest/url", json=payload),
        )

    def write_memory(
        self,
        *,
        collection_id: str,
        text: str,
        kind: str,
        title: str = "Memory",
        source_chunk_ids: list[str] | None = None,
        model_provider: str | None = None,
        model_name: str | None = None,
        model_version: str | None = None,
        subject_key: str | None = None,
        conflict_policy: str = "append",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {
            "X-Arvectum-Consumer": self._consumer,
            "X-Arvectum-Consumer-Key": self._consumer_key,
        }
        return cast(
            dict[str, Any],
            self.request_json(
                "POST",
                "/v1/memory",
                headers=headers,
                json={
                    "collection_id": collection_id,
                    "text": text,
                    "kind": kind,
                    "title": title,
                    "source_chunk_ids": source_chunk_ids or [],
                    "model_provider": model_provider,
                    "model_name": model_name,
                    "model_version": model_version,
                    "subject_key": subject_key,
                    "conflict_policy": conflict_policy,
                    "metadata": metadata or {},
                },
            ),
        )

    def delete_memory(self, record_id: str) -> None:
        headers = {
            "X-Arvectum-Consumer": self._consumer,
            "X-Arvectum-Consumer-Key": self._consumer_key,
        }
        self._request("DELETE", f"/v1/memory/{record_id}", headers=headers)

    def search(
        self,
        *,
        query: str,
        collections: list[str],
        limit: int,
        mode: str = "hybrid",
        lexical_weight: float = 1.0,
        vector_weight: float = 1.0,
        filters: dict[str, list[str]] | None = None,
        query_variants: list[str] | None = None,
        query_variant_weight: float = 0.5,
        terminology_groups: list[dict[str, Any]] | None = None,
        terminology_expansion_limit: int = 5,
        terminology_version: str | None = None,
        expand_query: bool = False,
        query_expansion_limit: int = 4,
        collapse_by_canonical_uri: bool = False,
        rerank: bool = False,
        rerank_candidates: int = 20,
        rerank_strategy: str = "cross_encoder",
    ) -> list[SearchHit]:
        headers: dict[str, str] = {}
        if self._consumer or self._consumer_key:
            headers["X-Arvectum-Consumer"] = self._consumer
            headers["X-Arvectum-Consumer-Key"] = self._consumer_key
        payload = cast(
            SearchResponse,
            self.request_json(
                "POST",
                "/v1/search",
                headers=headers or None,
                json={
                    "query": query,
                    "collections": collections,
                    "filters": filters or {},
                    "limit": limit,
                    "mode": mode,
                    "lexical_weight": lexical_weight,
                    "vector_weight": vector_weight,
                    "query_variants": query_variants or [],
                    "query_variant_weight": query_variant_weight,
                    "terminology_groups": terminology_groups or [],
                    "terminology_expansion_limit": terminology_expansion_limit,
                    "terminology_version": terminology_version,
                    "expand_query": expand_query,
                    "query_expansion_limit": query_expansion_limit,
                    "collapse_by_canonical_uri": collapse_by_canonical_uri,
                    "rerank": rerank,
                    "rerank_candidates": rerank_candidates,
                    "rerank_strategy": rerank_strategy,
                },
            ),
        )
        hits = payload.get("hits", [])
        if not isinstance(hits, list):
            raise DataPlatformError("Data Platform search returned invalid hits payload")
        return [cast(SearchHit, item) for item in hits if isinstance(item, dict)]

    def search_with_profile(
        self,
        *,
        query: str,
        collections: list[str],
        limit: int,
        profile: SearchProfile,
        filters: dict[str, list[str]] | None = None,
        query_variants: list[str] | None = None,
    ) -> list[SearchHit]:
        return self.search(
            query=query,
            collections=collections,
            limit=limit,
            mode=str(profile.get("mode", "hybrid")),
            lexical_weight=float(profile.get("lexical_weight", 1.0)),
            vector_weight=float(profile.get("vector_weight", 1.0)),
            filters=filters,
            query_variants=query_variants,
            query_variant_weight=float(profile.get("query_variant_weight", 0.5)),
            expand_query=bool(profile.get("expand_query", False)),
            query_expansion_limit=int(profile.get("query_expansion_limit", 4)),
            collapse_by_canonical_uri=bool(profile.get("collapse_by_canonical_uri", False)),
            rerank=bool(profile.get("rerank", False)),
            rerank_candidates=int(profile.get("rerank_candidates", 20)),
            rerank_strategy=str(profile.get("rerank_strategy", "cross_encoder")),
        )

    def create_connector_credential(
        self,
        *,
        connector: str,
        secrets: dict[str, str],
        label: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ConnectorCredential:
        return cast(
            ConnectorCredential,
            self.request_json(
                "POST",
                "/v1/connectors/credentials",
                headers=self._consumer_headers_required(),
                json={
                    "connector": connector,
                    "secrets": secrets,
                    "label": label,
                    "metadata": metadata or {},
                },
            ),
        )

    def list_connector_credentials(
        self,
        *,
        connector: str | None = None,
    ) -> list[ConnectorCredential]:
        params = {"connector": connector} if connector is not None else None
        return cast(
            list[ConnectorCredential],
            self.request_json(
                "GET",
                "/v1/connectors/credentials",
                headers=self._consumer_headers_required(),
                params=params,
            ),
        )

    def rotate_connector_credential(
        self,
        credential_id: str,
        *,
        secrets: dict[str, str],
        label: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ConnectorCredential:
        payload: dict[str, Any] = {
            "secrets": secrets,
            "label": label,
        }
        if metadata is not None:
            payload["metadata"] = metadata
        return cast(
            ConnectorCredential,
            self.request_json(
                "POST",
                f"/v1/connectors/credentials/{credential_id}/rotate",
                headers=self._consumer_headers_required(),
                json=payload,
            ),
        )

    def revoke_connector_credential(
        self,
        credential_id: str,
    ) -> ConnectorCredential:
        return cast(
            ConnectorCredential,
            self.request_json(
                "POST",
                f"/v1/connectors/credentials/{credential_id}/revoke",
                headers=self._consumer_headers_required(),
            ),
        )

    def discover(
        self,
        *,
        connector: str,
        query: str,
        cursor: str | None = None,
        limit: int = 10,
        credential_id: str | None = None,
    ) -> DiscoveryResponse:
        payload: dict[str, Any] = {
            "connector": connector,
            "query": query,
            "limit": limit,
        }
        if cursor is not None:
            payload["cursor"] = cursor
        if credential_id is not None:
            payload["credential_id"] = credential_id
        headers = (
            {
                "X-Arvectum-Consumer": self._consumer,
                "X-Arvectum-Consumer-Key": self._consumer_key,
            }
            if self._consumer or self._consumer_key
            else None
        )
        return cast(
            DiscoveryResponse,
            self.request_json(
                "POST",
                "/v1/discover",
                headers=headers,
                json=payload,
            ),
        )

    def research(
        self,
        *,
        query: str,
        collection_id: str,
        connector: str = "duckduckgo_html",
        credential_id: str | None = None,
        source_limit: int = 8,
        evidence_limit: int = 8,
        rerank: bool = False,
        expand_query: bool = False,
        execution_mode: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "query": query,
            "collection_id": collection_id,
            "connector": connector,
            "source_limit": source_limit,
            "evidence_limit": evidence_limit,
            "rerank": rerank,
            "expand_query": expand_query,
        }
        if credential_id is not None:
            payload["credential_id"] = credential_id
        if execution_mode is not None:
            payload["execution_mode"] = execution_mode
        headers = None
        if credential_id is not None:
            headers = self._consumer_headers_required()
        elif self._consumer or self._consumer_key:
            headers = self._consumer_headers_required()
        return cast(
            dict[str, Any],
            self.request_json(
                "POST",
                "/v1/research",
                headers=headers,
                json=payload,
            ),
        )

    def resolve_entity(
        self,
        *,
        entity_type: str,
        value: str,
        alias_kind: str = "name",
        limit: int = 20,
    ) -> EntityResolveResponse:
        return cast(
            EntityResolveResponse,
            self.request_json(
                "POST",
                "/v1/entities/resolve",
                json={
                    "entity_type": entity_type,
                    "value": value,
                    "alias_kind": alias_kind,
                    "limit": limit,
                },
            ),
        )

    def create_entity(
        self,
        *,
        entity_type: str,
        canonical_name: str,
        aliases: list[EntityAliasInput] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Entity:
        return cast(
            Entity,
            self.request_json(
                "POST",
                "/v1/entities",
                json={
                    "entity_type": entity_type,
                    "canonical_name": canonical_name,
                    "aliases": aliases or [],
                    "metadata": metadata or {},
                },
            ),
        )

    def create_entity_relation(
        self,
        *,
        source_entity_id: str,
        target_entity_id: str,
        relation_type: str,
        source_collection_id: str | None = None,
        resource_id: str | None = None,
        document_id: str | None = None,
        chunk_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> EntityRelation:
        payload: dict[str, Any] = {
            "source_entity_id": source_entity_id,
            "target_entity_id": target_entity_id,
            "relation_type": relation_type,
            "metadata": metadata or {},
        }
        for key, value in {
            "source_collection_id": source_collection_id,
            "resource_id": resource_id,
            "document_id": document_id,
            "chunk_id": chunk_id,
        }.items():
            if value is not None:
                payload[key] = value
        return cast(
            EntityRelation,
            self.request_json(
                "POST",
                "/v1/entity-relations",
                json=payload,
            ),
        )


DataPlatformHttpClient = DataPlatformClient
