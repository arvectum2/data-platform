"""Content-free diagnostics for the existing internal-error boundary."""
from __future__ import annotations

import asyncio
import json
import logging

import anyio
import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as DatabaseTimeoutError

from arvectum_data.api.errors import internal_error_category, map_service_error
from arvectum_data.api.ingest_observability import IngestTrace, begin, end, timed_phase
from arvectum_data.indexing import EmbeddingServerUnavailableError

PRIVATE = "synthetic-private-uri-token-document-content"


@pytest.mark.parametrize(
    ("exc", "category"),
    [
        (EmbeddingServerUnavailableError(PRIVATE), "embedding_unavailable"),
        (IntegrityError(PRIVATE, {}, RuntimeError(PRIVATE)), "database_integrity"),
        (OperationalError(PRIVATE, {}, RuntimeError(PRIVATE)), "database_operational"),
        (DatabaseTimeoutError(PRIVATE), "database_timeout"),
        (TimeoutError(PRIVATE), "timeout"),
        (MemoryError(PRIVATE), "memory"),
        (OSError(PRIVATE), "io_failure"),
        (TypeError(PRIVATE), "type_error"),
        (RuntimeError(PRIVATE), "runtime_error"),
        (Exception(PRIVATE), "other"),
    ],
)
def test_internal_category_is_bounded(exc: Exception, category: str) -> None:
    assert internal_error_category(exc) == category


def test_nested_phase_logs_only_safe_labels(caplog: pytest.LogCaptureFixture) -> None:
    trace = IngestTrace()
    token = begin(trace)
    try:
        with caplog.at_level(logging.ERROR):
            try:
                with timed_phase("prepare"):
                    with timed_phase("embedding"):
                        raise RuntimeError(PRIVATE)
            except RuntimeError as exc:
                response = map_service_error(exc)
        assert response.status_code == 500
        assert response.detail == "internal data platform error"
        assert "phase=embedding category=runtime_error" in caplog.text
        assert PRIVATE not in caplog.text
        assert PRIVATE not in json.dumps(trace.numeric_sample())
        assert "_failed_exception" not in trace.numeric_sample()
        assert all(not record.exc_info for record in caplog.records)
    finally:
        end(token)
    assert trace._failed_exception is None


def test_worker_thread_phase_is_visible_to_route(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        trace = IngestTrace()
        token = begin(trace)
        try:
            def worker() -> None:
                with timed_phase("persist"):
                    raise RuntimeError(PRIVATE)

            try:
                await anyio.to_thread.run_sync(worker)
            except RuntimeError as exc:
                assert map_service_error(exc).status_code == 500
        finally:
            end(token)

    asyncio.run(scenario())
    assert "phase=persist category=runtime_error" in caplog.text
    assert PRIVATE not in caplog.text


def test_unrelated_failure_does_not_inherit_previous_phase(
    caplog: pytest.LogCaptureFixture,
) -> None:
    trace = IngestTrace()
    token = begin(trace)
    first = RuntimeError(PRIVATE)
    try:
        try:
            with timed_phase("lookup"):
                raise first
        except RuntimeError:
            pass
        assert map_service_error(RuntimeError(PRIVATE)).status_code == 500
        assert "phase=outside_timed_phase category=runtime_error" in caplog.text
    finally:
        end(token)


def test_known_error_contract_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    response = map_service_error(ValueError("synthetic invalid input"))
    assert response.status_code == 400
    assert response.detail == "synthetic invalid input"
    assert "dp_unhandled_service_error" not in caplog.text


def test_http_boundary_distinguishes_413_from_500(monkeypatch, caplog):
    import importlib

    from fastapi.testclient import TestClient

    from arvectum_data.api.config import Settings

    app_module = importlib.import_module("arvectum_data.api.app")
    monkeypatch.setattr(app_module, "configure_logging", lambda level: None)

    class SyntheticRuntime:
        def __init__(self):
            self.calls = 0

        def process_document_bytes(self, **kwargs):
            self.calls += 1
            raise AssertionError("oversized upload reached processing")

        def ingest_document_bytes(self, **kwargs):
            self.calls += 1
            with timed_phase("embedding"):
                raise RuntimeError(PRIVATE)

    runtime = SyntheticRuntime()
    app = app_module.create_app(
        Settings(
            _env_file=None,
            database_url="",
            internal_api_key="synthetic-key",
            max_upload_bytes=4,
            async_ingest_max_bytes=4,
        ),
        platform_service=runtime,
    )
    client = TestClient(app)
    headers = {"X-Arvectum-Key": "synthetic-key"}
    for path in ("/v1/process/document", "/v1/ingest/document"):
        oversized = client.post(
            path,
            data={"collection_id": "synthetic:fixture"},
            files={"file": ("synthetic.txt", b"12345", "text/plain")},
            headers=headers,
        )
        assert oversized.status_code == 413
    assert runtime.calls == 0

    failure = client.post(
        "/v1/ingest/document",
        data={"collection_id": "synthetic:fixture"},
        files={"file": ("synthetic.txt", b"1234", "text/plain")},
        headers=headers,
    )
    assert failure.status_code == 500
    assert failure.json() == {"detail": "internal data platform error"}
    assert runtime.calls == 1
    assert "phase=embedding category=runtime_error" in caplog.text
    assert PRIVATE not in caplog.text
    assert PRIVATE not in failure.text
    assert app.state.ingest_phase_samples[-1]["status_code"] == 500


def test_ingest_route_reports_real_provider_outage_as_503(monkeypatch, caplog):
    import importlib
    import urllib.error

    from fastapi.testclient import TestClient

    from arvectum_data.api.config import Settings
    from arvectum_data.api.service_mixins.retrieval import RetrievalServiceMixin
    from arvectum_data.indexing import LlamaCppEmbeddingProvider

    app_module = importlib.import_module("arvectum_data.api.app")
    monkeypatch.setattr(app_module, "configure_logging", lambda level: None)
    calls = []

    def down(request, **kwargs):
        calls.append(request.data)
        raise urllib.error.URLError(PRIVATE)

    monkeypatch.setattr("urllib.request.urlopen", down)

    class Runtime(RetrievalServiceMixin):
        def ingest_document_bytes(self, **kwargs):
            with timed_phase("embedding"):
                self._embed_texts_with_retry([kwargs["content"].decode()])
            raise AssertionError("unreachable success")

    runtime = Runtime()
    settings = Settings(
        _env_file=None, database_url="", internal_api_key="synthetic-key",
        embedding_retry_max_attempts=3, embedding_retry_base_delay_seconds=0,
        embedding_retry_max_delay_seconds=0,
    )
    runtime.settings = settings
    runtime.embedding_provider = LlamaCppEmbeddingProvider(
        model_name="synthetic", base_url="http://example.invalid/v1", dimension=2,
    )
    app = app_module.create_app(settings, platform_service=runtime)
    client = TestClient(app)
    response = client.post(
        "/v1/ingest/document",
        data={"collection_id": "synthetic:fixture"},
        files={"file": ("synthetic.txt", b"exact synthetic source", "text/plain")},
        headers={"X-Arvectum-Key": "synthetic-key"},
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "embedding service temporarily unavailable"}
    assert len(calls) == 3 and calls[0] == calls[1] == calls[2]
    assert "phase=embedding category=embedding_unavailable" in caplog.text
    assert PRIVATE not in caplog.text + response.text
    sample = app.state.ingest_phase_samples[-1]
    assert sample["status_code"] == 503 and sample["embedding_retries"] == 2
    # The existing non-ingest error contract stays unchanged.
    assert map_service_error(EmbeddingServerUnavailableError(PRIVATE)).status_code == 500
