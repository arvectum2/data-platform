# Data Platform API service boundaries

Current technical boundary: PR142 removed commercial runtime; PR145 restored bounded ingest diagnostics. This document supersedes the historical architecture description from October 2026. It describes the repository, not a deployed consumer contract or production acceptance.

`api/service.py:DataPlatformService` is the sole application-service facade. Existing domain-specific API routers call it; do not recreate old bundled routes. Preserve the technical API v1, authentication, tenant/collection isolation, quotas, request diagnostics and SDK contracts. Commercial tariffs, usage ledgers, billing, payments and invoices are not runtime responsibilities of Data Platform. Historical ORM metadata and migrations are retained solely for compatibility and do not authorize activation or data retirement.

| Module | Ownership |
|---|---|
| `api/async_ingest.py` | Durable asynchronous ingest admission, lifecycle, cancellation and readiness. |
| `api/service_mixins/access.py` | Consumer-to-tenant association, collection authorization, technical quotas and database/health access. |
| `consumer_keys.py` | API key issuance, PostgreSQL advisory lock, authentication, rotation and revocation; no plaintext secret persistence. |
| `connector_credentials.py` | Encryption and tenant-bound connector credential lifecycle. |
| `connector_discovery.py` | Connector registry, discovery, credential-aware selection and resource ingestion. |
| `model_readiness.py` | Model routing and model-role readiness/metrics. |
| `collections.py`, `retrieval.py`, `memory_sync.py`, `graph.py`, `extraction.py` | Collection, indexing/search, memory/synchronization, graph and extraction responsibilities. |
| `api/ingest_observability.py`, `api/errors.py` | Bounded phase/category diagnostics; content-free unexpected-error records; temporary dependency failure on synchronous document ingest. |

## Dependency and regression rules

- Cross-domain calls use the facade; do not directly import or instantiate sibling mixins. Preserve the tested composition order and single operation ownership.
- Preserve technical public signatures, route registration, error behavior and SDK schemas. Intentional changes to the wire contract require reviewed consumer compatibility evidence. PR145 changes only the temporary dependency failure response of synchronous document ingest to 503.
- Preserve transaction and authorization behavior, including the consumer-key advisory lock. Do not restore commercial routes, mixins or ledger writes from historical branches. Legacy schema retirement requires separate authorization.
- PostgreSQL integration/concurrency, API/SDK contract, native roadmap and exact CI provenance checks are mandatory for changes. Offline tests and disposable CI do not establish production SLO or live consumer acceptance.
- Historical source checkpoints and migration files are not instructions to change a running release. Do not update current-task or source acceptance status from this document.
