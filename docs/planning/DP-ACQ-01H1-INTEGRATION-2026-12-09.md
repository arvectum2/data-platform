# DP-ACQ-01H1 — integration preparation

Independent technical GO on the exact F06-R1 candidate: F01–F06 and 11/11 SQL groups. A–G GO retained. Final review manifest SHA256 e9020c92c9f1c6a7ea50028b3ce5b6237b00c9e9eb9fdca0f6a6f2a1ea5c871f. Control: PostgreSQL 19.0, pgvector 0.8.7.

The Python SDK 0.5.0 is a proposed additive release for the v1 structured_collection_export_v1 capability (explicit consumer authentication, manifest and pinned batch). No SDK release, deployment, live source activation, automatic latest selection, retention change or cutover approved here. JavaScript SDK is unchanged; no new JS parity claim.

Integration-only delta: independent disposable database setup and SQLite/PG test selection; test fixture portability in TA; SDK version metadata. Accepted runtime files unchanged. Canonical CI, reviewed integration delta, published and verified wheel, updated hashed TA locks and consumer regression gates must pass before promotion.

H2 parallel parity remains pending. Operational admission NO-GO. pgvector 1.0.0 is a separate laboratory lane.
