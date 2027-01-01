from __future__ import annotations

import json

import httpx
import pytest

from arvectum_data_client import (
    DataPlatformAuthenticationError,
    DataPlatformClient,
    DataPlatformConflictError,
    DataPlatformError,
    DataPlatformRateLimitError,
    DataPlatformUnavailableError,
)


def _client(handler) -> DataPlatformClient:
    transport = httpx.MockTransport(handler)
    return DataPlatformClient(
        base_url="http://data-platform.test",
        api_key="internal-secret",
        consumer="growth-agent",
        consumer_key="consumer-secret",
        client=httpx.Client(
            base_url="http://data-platform.test",
            transport=transport,
            headers={"X-Arvectum-Key": "internal-secret"},
        ),
    )


def test_contract_and_required_major() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Arvectum-Key"] == "internal-secret"
        assert request.url.path == "/v1/contract"
        return httpx.Response(
            200,
            json={
                "name": "arvectum-data-consumer",
                "version": "1.0",
                "api_prefix": "/v1",
                "capabilities": ["search"],
                "internal_api_key_header": "X-Arvectum-Key",
                "consumer_id_header": "X-Arvectum-Consumer",
                "consumer_key_header": "X-Arvectum-Consumer-Key",
            },
        )

    client = _client(handler)
    assert client.require_contract(1)["version"] == "1.0"


def test_search_preserves_consumer_identity_and_contract_shape() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/search"
        assert request.headers["X-Arvectum-Consumer"] == "growth-agent"
        assert request.headers["X-Arvectum-Consumer-Key"] == "consumer-secret"
        payload = json.loads(request.content)
        assert payload["query"] == "кабель"
        assert payload["collections"] == ["growth:products"]
        assert payload["vector_weight"] == 4.0
        return httpx.Response(
            200,
            json={
                "query": "кабель",
                "hits": [
                    {
                        "chunk_id": "chunk-1",
                        "document_id": "doc-1",
                        "resource_id": "resource-1",
                        "canonical_uri": "https://example.com/product",
                        "title": "Кабель",
                        "preview": "Кабель силовой",
                        "text": "Кабель силовой",
                        "scores": {
                            "lexical": 0.5,
                            "vector": 0.8,
                            "fusion": 0.9,
                        },
                        "evidence": [],
                        "metadata": {},
                    }
                ],
            },
        )

    client = _client(handler)
    hits = client.search(
        query="кабель",
        collections=["growth:products"],
        limit=5,
        vector_weight=4.0,
    )
    assert hits[0]["scores"]["fusion"] == 0.9


def test_process_document_uses_multipart_contract() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/process/document"
        content_type = request.headers["Content-Type"]
        assert content_type.startswith("multipart/form-data;")
        body = request.content
        assert b'name="collection_id"' in body
        assert b"test:processing" in body
        assert b"sample.txt" in body
        return httpx.Response(
            200,
            json={
                "resource_id": "resource-1",
                "document_id": "doc-1",
                "collection_id": "test:processing",
                "canonical_uri": "test://sample",
                "title": "sample",
                "media_type": "text/plain",
                "extraction_status": "extracted",
                "metadata": {
                    "pdf_pages": [{"page_number": 1, "native_char_count": 0, "needs_ocr": True}],
                    "ocr": {
                        "provider": "tesseract",
                        "page_numbers": [1],
                        "mean_confidence": 93.16,
                        "pages": [],
                    },
                },
                "text": "hello",
                "chunks": [
                    {
                        "chunk_id": "chunk-1",
                        "ordinal": 0,
                        "text": "hello",
                        "content_hash": "hash",
                        "char_start": 0,
                        "char_end": 5,
                        "token_estimate": 1,
                    }
                ],
            },
        )

    client = _client(handler)
    payload = client.process_document(
        collection_id="test:processing",
        canonical_uri="test://sample",
        title="sample",
        content=b"hello",
        filename="sample.txt",
        content_type="text/plain",
        min_chunk_chars=1,
    )
    assert payload["extraction_status"] == "extracted"
    assert payload["metadata"]["ocr"]["provider"] == "tesseract"
    assert payload["metadata"]["ocr"]["mean_confidence"] == 93.16
    assert payload["chunks"][0]["chunk_id"] == "chunk-1"


def test_http_error_exposes_status_method_and_path() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "database unavailable"})

    client = _client(handler)
    with pytest.raises(DataPlatformError) as exc_info:
        client.collection_stats("missing")
    assert exc_info.value.status_code == 503
    assert exc_info.value.method == "GET"
    assert exc_info.value.path == "/v1/collections/missing/stats"


def test_collection_naming_helper_is_domain_neutral() -> None:
    from arvectum_data_client import build_collection_id

    assert build_collection_id("domain", "scope", "rev1") == "domain:scope:rev1"
    with pytest.raises(ValueError, match="must not contain"):
        build_collection_id("domain", "bad:scope")


def test_search_with_profile_forwards_consumer_owned_weights() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["mode"] == "hybrid"
        assert payload["lexical_weight"] == 1.0
        assert payload["vector_weight"] == 4.0
        assert payload["query_variant_weight"] == 0.7
        assert payload["collapse_by_canonical_uri"] is True
        assert payload["rerank_strategy"] == "cross_encoder"
        return httpx.Response(200, json={"query": "q", "hits": []})

    client = _client(handler)
    assert (
        client.search_with_profile(
            query="q",
            collections=["domain:scope:rev1"],
            limit=10,
            profile={
                "mode": "hybrid",
                "lexical_weight": 1.0,
                "vector_weight": 4.0,
                "query_variant_weight": 0.7,
                "collapse_by_canonical_uri": True,
            },
        )
        == []
    )


def test_connector_credential_sdk_contract() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        assert request.headers["X-Arvectum-Consumer"] == "growth-agent"
        assert request.headers["X-Arvectum-Consumer-Key"] == "consumer-secret"
        if request.url.path == "/v1/connectors/credentials":
            if request.method == "POST":
                payload = json.loads(request.content)
                assert payload["connector"] == "private-search"
                assert payload["secrets"] == {"api_key": "secret"}
                return httpx.Response(
                    200,
                    json={
                        "credential_id": "cred-1",
                        "tenant_id": "tenant-1",
                        "consumer_id": "growth-agent",
                        "connector": "private-search",
                        "label": "key",
                        "status": "active",
                        "metadata": {},
                        "created_at": "2026-10-06T00:00:00Z",
                        "revoked_at": None,
                    },
                )
            return httpx.Response(200, json=[])
        if request.url.path == "/v1/discover":
            payload = json.loads(request.content)
            assert payload["credential_id"] == "cred-1"
            return httpx.Response(
                200,
                json={"resources": [], "next_cursor": None, "warnings": []},
            )
        if request.url.path == "/v1/research":
            payload = json.loads(request.content)
            assert payload["connector"] == "private-search"
            assert payload["credential_id"] == "cred-1"
            assert payload["collection_id"] == "research:private"
            return httpx.Response(
                200,
                json={
                    "query": "supplier",
                    "answer": None,
                    "claims": [],
                    "contradictions": [],
                    "uncertainty": "disabled",
                    "abstained": True,
                    "sources": [],
                    "evidence": [],
                    "warnings": [],
                    "diagnostics": None,
                },
            )
        raise AssertionError(request.url.path)

    client = _client(handler)
    created = client.create_connector_credential(
        connector="private-search",
        secrets={"api_key": "secret"},
        label="key",
    )
    assert created["credential_id"] == "cred-1"
    assert client.list_connector_credentials() == []
    assert (
        client.discover(
            connector="private-search",
            query="supplier",
            credential_id="cred-1",
        )["resources"]
        == []
    )
    assert (
        client.research(
            query="supplier",
            collection_id="research:private",
            connector="private-search",
            credential_id="cred-1",
            execution_mode="research",
        )["abstained"]
        is True
    )
    assert calls == [
        ("POST", "/v1/connectors/credentials"),
        ("GET", "/v1/connectors/credentials"),
        ("POST", "/v1/discover"),
        ("POST", "/v1/research"),
    ]


@pytest.mark.parametrize(
    ("http_status", "error_class", "retryable"),
    [
        (401, DataPlatformAuthenticationError, False),
        (403, DataPlatformAuthenticationError, False),
        (409, DataPlatformConflictError, False),
        (429, DataPlatformRateLimitError, True),
        (502, DataPlatformUnavailableError, True),
        (503, DataPlatformUnavailableError, True),
        (504, DataPlatformUnavailableError, True),
        (400, DataPlatformError, False),
        (404, DataPlatformError, False),
    ],
)
def test_sdk_typed_errors_remain_backwards_compatible(http_status, error_class, retryable):
    client = _client(lambda request: httpx.Response(http_status, json={"detail": "failed"}))
    with pytest.raises(error_class) as exc_info:
        client.collection_stats("test")
    assert isinstance(exc_info.value, DataPlatformError)
    assert exc_info.value.status_code == http_status
    assert exc_info.value.retryable is retryable


def test_sdk_network_error_is_typed_unavailable_without_status_code():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = _client(handler)
    with pytest.raises(DataPlatformUnavailableError) as exc_info:
        client.collection_exists("test")
    assert exc_info.value.status_code is None
    assert exc_info.value.retryable is True
    assert exc_info.value.path == "/v1/collections/test"


def test_sdk_404_aware_collection_lookup_still_works():
    client = _client(lambda request: httpx.Response(404))
    assert client.collection_exists("missing") is False


def test_sdk_sends_generic_ontology_to_data_platform_not_handcrafted_variants() -> None:
    """Supplier products beyond Power Quality can use same generic DP contract."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/search"
        body = json.loads(request.content)
        assert body["query"] == "МРТ в техническом задании"
        assert body["query_variants"] == []
        assert body["terminology_expansion_limit"] == 3
        assert body["terminology_version"] == "medical-imaging/0.1"
        assert body["terminology_groups"] == [
            {
                "id": "medical-imaging",
                "aliases": ["МРТ", "MRI", "магнитно-резонансная томография"],
                "contexts": ["диагностика"],
                "exclusions": [],
                "ambiguous_aliases": [],
            }
        ]
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "chunk_id": "c-1",
                        "document_id": "d-1",
                        "resource_id": "r-1",
                        "canonical_uri": "https://example.org/medical-technical.xml",
                        "title": "Medical",
                        "text": "Поставка МРТ",
                        "preview": "Поставка МРТ",
                        "scores": {"lexical": 0.5, "vector": 0.8, "fusion": 0.75},
                        "evidence": [],
                        "metadata": {
                            "terminology_matches": [
                                {
                                    "id": "medical-imaging",
                                    "terms": ["МРТ"],
                                    "contexts": [],
                                    "classification": "explicit_technical_candidate",
                                }
                            ]
                        },
                    }
                ]
            },
        )

    client = _client(handler)
    hits = client.search(
        query="МРТ в техническом задании",
        collections=["tenant:medical-source"],
        limit=10,
        terminology_groups=[
            {
                "id": "medical-imaging",
                "aliases": ["МРТ", "MRI", "магнитно-резонансная томография"],
                "contexts": ["диагностика"],
                "exclusions": [],
                "ambiguous_aliases": [],
            }
        ],
        terminology_expansion_limit=3,
        terminology_version="medical-imaging/0.1",
    )
    assert hits[0]["metadata"]["terminology_matches"][0]["id"] == "medical-imaging"


def test_durable_async_ingest_sdk_receipt_and_poll_do_not_claim_searchability() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/v1/ingest/jobs":
            assert request.method == "POST"
            assert request.headers["Idempotency-Key"] == "synthetic-document-012345"
            assert request.headers["X-Arvectum-Key"] == "internal-secret"
            body = request.read()
            assert b"synthetic large content" in body
            assert b'name="collection_id"' in body
            assert b"tender:stable:revision" in body
            return httpx.Response(
                202,
                json={
                    "job_id": "job-01",
                    "collection_id": "tender:stable:revision",
                    "status": "queued",
                    "attempts": 0,
                    "created_at": "2026-11-23T00:00:00Z",
                    "completed_at": None,
                    "result": None,
                },
            )
        if request.url.path == "/v1/ingest/jobs/job-01":
            assert request.url.params["collection_id"] == "tender:stable:revision"
            if request.method == "DELETE":
                return httpx.Response(409, json={"detail": "running"})
            return httpx.Response(
                200,
                json={
                    "job_id": "job-01",
                    "collection_id": "tender:stable:revision",
                    "status": "completed",
                    "attempts": 1,
                    "created_at": "2026-11-23T00:00:00Z",
                    "completed_at": "2026-11-23T00:00:04Z",
                    "result": {"resource_id": "resource-01", "document_id": "doc-01", "chunks": 5},
                },
            )
        if request.url.path == "/v1/support/ingest-jobs":
            return httpx.Response(200, json={"status": "diagnostic_only_no_slo_assigned"})
        raise AssertionError(str(request.url))

    c = _client(handler)
    receipt = c.enqueue_ingest_document_bytes(
        collection_id="tender:stable:revision",
        canonical_uri="tender-chunk://chunk-123",
        title="Tender evidence",
        content=b"synthetic large content",
        filename="evidence.txt",
        idempotency_key="synthetic-document-012345",
        content_type="text/plain",
        pre_chunked=True,
    )
    assert receipt["status"] == "queued" and receipt["result"] is None
    polled = c.get_ingest_job(collection_id="tender:stable:revision", job_id=receipt["job_id"])
    assert polled["status"] == "completed"
    assert polled["result"]["chunks"] == 5
    with pytest.raises(DataPlatformConflictError):
        c.cancel_queued_ingest_job(collection_id="tender:stable:revision", job_id="job-01")
    assert c.async_ingest_metrics()["status"] == "diagnostic_only_no_slo_assigned"
    assert calls == [
        ("POST", "/v1/ingest/jobs"),
        ("GET", "/v1/ingest/jobs/job-01"),
        ("DELETE", "/v1/ingest/jobs/job-01"),
        ("GET", "/v1/support/ingest-jobs"),
    ]


@pytest.mark.parametrize("status", [200, 201])
def test_async_sdk_refuses_non_202_admission(status: int) -> None:
    c = _client(
        lambda r: httpx.Response(
            status,
            json={
                "job_id": "pretend-job",
                "collection_id": "test-collection",
                "status": "queued",
            },
        )
    )
    with pytest.raises(DataPlatformError, match="durable queue admission"):
        c.enqueue_ingest_document_bytes(
            collection_id="test-collection",
            canonical_uri="synth://sample",
            title="Synthetic",
            content=b"data",
            filename="sample.txt",
            idempotency_key="valid-key-000000",
        )


def test_document_multipart_metadata_preserves_each_route_contract() -> None:
    from email import policy
    from email.parser import BytesParser

    observed = []

    def handler(request: httpx.Request) -> httpx.Response:
        envelope = ("Content-Type: " + request.headers["Content-Type"] + "\r\n\r\n").encode()
        parts = list(BytesParser(policy=policy.default).parsebytes(envelope + request.read()).iter_parts())
        fields = [(part.get_param("name", header="content-disposition"), part.get_payload(decode=True))
                  for part in parts[:-1]]
        upload = parts[-1]
        assert upload.get_param("name", header="content-disposition") == "file"
        assert upload.get_filename() == "evidence.txt"
        assert upload.get_content_type() == "text/plain"
        assert upload.get_payload(decode=True) == b"fixture content"
        observed.append((request.url.path, fields))
        if request.url.path == "/v1/ingest/jobs":
            return httpx.Response(202, json={"job_id": "fixture-job", "collection_id": "fixture:docs",
                "status": "queued", "attempts": 0, "created_at": "2026-01-01T00:00:00Z",
                "completed_at": None, "result": None})
        return httpx.Response(200, json={})

    client = _client(handler)
    document = dict(collection_id="fixture:docs", title="Title", canonical_uri="fixture://doc",
                    content=b"fixture content", filename="evidence.txt", content_type="text/plain")
    client.process_document(**document, chunk_size_chars=100, overlap_chars=10, min_chunk_chars=5, max_chars=500)
    client.ingest_document_bytes(**document, pre_chunked=False)
    client.enqueue_ingest_document_bytes(**document, pre_chunked=True, idempotency_key="synthetic-fixture")
    base = [("collection_id", b"fixture:docs"), ("title", b"Title"), ("canonical_uri", b"fixture://doc")]
    assert observed == [
        ("/v1/process/document", base + [("chunk_size_chars", b"100"), ("overlap_chars", b"10"),
                                         ("min_chunk_chars", b"5"), ("max_chars", b"500")]),
        ("/v1/ingest/document", base + [("pre_chunked", b"false")]),
        ("/v1/ingest/jobs", [base[0], base[2], base[1], ("pre_chunked", b"true")]),
    ]
