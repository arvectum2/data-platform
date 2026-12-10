from __future__ import annotations

import logging

from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as DatabaseTimeoutError

from ..indexing import EmbeddingServerUnavailableError
from .ingest_observability import failure_phase
from .async_ingest import (
    IngestFeatureDisabled,
    IngestJobNotFound,
    IngestJobConflict,
    IngestJobQueueFull,
)
from ..acquisition.security import UnsafeURL
from .service_support import CollectionGenerationChanged
from .service import (
    CollectionAccessDenied,
    CollectionNotFound,
    ConnectorCredentialNotFound,
    ConsumerKeyNotFound,
    EmbeddingContractMismatch,
    EntityNotFound,
    IndexJobNotFound,
    MemoryNotFound,
    PlatformNotConfigured,
    TenantQuotaExceeded,
)


logger = logging.getLogger(__name__)


def internal_error_category(exc: Exception) -> str:
    """Bounded diagnostic labels only; never format an exception or its type."""
    if isinstance(exc, EmbeddingServerUnavailableError):
        return "embedding_unavailable"
    if isinstance(exc, IntegrityError):
        return "database_integrity"
    if isinstance(exc, OperationalError):
        return "database_operational"
    if isinstance(exc, DatabaseTimeoutError):
        return "database_timeout"
    if isinstance(exc, DBAPIError):
        return "database_driver"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, MemoryError):
        return "memory"
    if isinstance(exc, OSError):
        return "io_failure"
    if isinstance(exc, TypeError):
        return "type_error"
    if isinstance(exc, RuntimeError):
        return "runtime_error"
    return "other"


def map_service_error(exc: Exception) -> HTTPException:
    if isinstance(exc, IngestFeatureDisabled):
        return HTTPException(status_code=503, detail="asynchronous ingest disabled")
    if isinstance(exc, IngestJobNotFound):
        return HTTPException(status_code=404, detail="ingest job or collection not found")
    if isinstance(exc, IngestJobConflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, IngestJobQueueFull):
        return HTTPException(status_code=429, detail="asynchronous ingest queue at capacity")
    if isinstance(exc, PlatformNotConfigured):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, CollectionGenerationChanged):
        return HTTPException(status_code=409, detail="structured export generation changed")
    if isinstance(exc, CollectionNotFound):
        return HTTPException(status_code=404, detail="collection not found")
    if isinstance(exc, ConsumerKeyNotFound):
        return HTTPException(status_code=404, detail="consumer key not found")
    if isinstance(exc, ConnectorCredentialNotFound):
        return HTTPException(status_code=404, detail="connector credential not found")
    if isinstance(exc, CollectionAccessDenied):
        return HTTPException(status_code=403, detail="collection access denied")
    if isinstance(exc, TenantQuotaExceeded):
        return HTTPException(status_code=429, detail=str(exc))
    if isinstance(exc, IndexJobNotFound):
        return HTTPException(status_code=404, detail="index job not found")
    if isinstance(exc, MemoryNotFound):
        return HTTPException(status_code=404, detail="memory not found")
    if isinstance(exc, EntityNotFound):
        return HTTPException(status_code=404, detail="entity not found")
    if isinstance(exc, (EmbeddingContractMismatch, UnsafeURL, ValueError)):
        return HTTPException(status_code=400, detail=str(exc))
    logger.error(
        "dp_unhandled_service_error phase=%s category=%s",
        failure_phase(exc),
        internal_error_category(exc),
        exc_info=False,
    )
    return HTTPException(status_code=500, detail="internal data platform error")


def map_document_ingest_error(exc: EmbeddingServerUnavailableError) -> HTTPException:
    """Retryable dependency outage, not an unknown internal document-ingest fault."""
    logger.warning(
        "dp_document_ingest_unavailable phase=%s category=embedding_unavailable",
        failure_phase(exc),
        exc_info=False,
    )
    return HTTPException(status_code=503, detail="embedding service temporarily unavailable")
