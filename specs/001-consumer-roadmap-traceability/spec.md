# Data Platform — consumer roadmap and acceptance traceability

Draft, main 3900d42cfe76ba47c4d0b7ec98ce7620a0f31f11. Existing public contracts, OS boundaries and native DP-* IDs remain authoritative. No change to portfolio disposition, deployment, API or model configuration.

- DP-SDD-R01: Preserve native roadmap content, IDs, unmarked requirements and current-task checkpoint. Original roadmap: 360 checkbox occurrences, including 27 unchecked; not unique active tasks.
- DP-SDD-R02: Map generic extraction/ingestion/search/SDK and consumer contracts to existing criteria and exact tests. Preserve public API v1, consumer SDK compatibility and security/tenant/provenance boundaries; historical version statements require reconciliation to actual current contracts.
- DP-SDD-R03: Keep product-specific semantics in consumers; independently verify Tender Agent, OS and Compliance reuse through public contracts. No new cross-repository commitment.
- DP-SDD-R04: Compare actual model/extraction/retrieval quality, latency and resources on a defined representative evidence set, with failure/omission explicit. Existing local experiments and source-only results are not production acceptance.
- DP-SDD-R05: Production deployment, model/runtime changes and resource spending require separate applicable approval. Do not promote optional work without a real consumer and confirmed business value.

Authoritative scope: [roadmap](../../docs/ROADMAP.md), [checkpoint](../../.agent/current-task.yaml). Existing refactor acceptance is linked from the roadmap.

**Уточнение DP-SDD-R02/R03/R04 от 31.12.2026 (требования, не исполнение).** Владелец подтвердил исходную архитектуру: пассивный общий корпус допущенных источников для профильного поиска в TA/AMC. Технический [контракт потребителя](../../docs/architecture/TDP_CONSUMER_BOUNDARY_2026-10-09.md) и [потребительская дорожная карта](../../docs/planning/DEVELOPMENT_ROADMAP_2026-12-07.md) задают расширение существующего объёма: DP — generic source custody/collection/search/provenance/extraction на допущенной нагрузке, TA — идентичность/редакции закупок, предметный запрос, профили и частные решения. Обязательны явные публично разрешённые и tenant-restricted области, межтенантные отрицательные испытания, версионные доказательства, поиск по профилю без повторного сбора; не вводить второй закупочный реестр или LLM-анализ всего рынка. Существующие критерии D01–D08/DP-SDD-R01…R05 и допускающие гейты неизменны; новый source/runtime доступ не подразумевается. Доказательства ещё не получены.
