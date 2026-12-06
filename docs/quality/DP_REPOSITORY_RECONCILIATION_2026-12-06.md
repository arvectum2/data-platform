# Data Platform repository reconciliation — 2026-12-06

Status: local candidate only; no merge, deployment, production acceptance or PR closure.
Base: `ec6cac92fa42897df8a908f4b7c3d5a3d292febe` (GitHub and GitVerse main at inventory).

## R1 — CI

Main CI run 45433915781 failed only in disposable-http-e2e, first authenticated TCP connection before Alembic or app start. The previous green main has identical harness. Hypothesis: Docker PostgreSQL initialization temporarily accepts local Unix-socket connections, so socket-only pg_isready can report healthy before final TCP listener. Candidate checks TCP explicitly; full Linux CI rerun required, hypothesis not proven. No test skipped or SLO relaxed.

## R2 — open PR dispositions (proposed, not closure)

- #72 `033b802f81ba3f50147712bf8fff9d0f84627029`: transplant transport/security/test changes only; preserve historical benchmark document and JSON. Do not reapply stale roadmap diff. New live throughput not measured.
- #77 `555d676e55277a3d94127925d511241cb99403c4`: current ROADMAP already records product capabilities and remaining private GitHub, merchant, Arvectum OS live gates. Do not restore October pilot-ready blanket assertion over current SLO incidents. Preserve source commit and reconcile the summary in the roadmap review stage.
- #78 `94d985f3ce498efcdb20c6c5a04aff015794ef64`: current ROADMAP and MODEL_REFRESH_BENCHMARKS include benchmark-only sequencing, incumbent stack, isolated index and acceptance criteria, plus later Russian-model evidence. Preserve original source; assess residual Qwen3-VL-2B candidate, periodic review cadence, explicit rollback and promotion/rejection log criteria during roadmap review. No model promotion.
- #125 `92f5ebc897c1c734ce5a710c88bfe4b6472b034b`: transplant code and tests; historic ODT checkpoint and source-proof note retained verbatim, not renewed acceptance. Independent synthetic probe reproduced DTD entity expansion through UTF-16; added XML parser-level DTD rejection and four encoded regression cases. No private original re-read or Tender Agent rerun.
- #129 `1323a1e6378ab42eadace218c1d18d6cc9137759`: transplant code and tests; retain historical checkpoint, do not replace .agent/current-task.yaml. Applicable merge/review gate remains open.

## Candidate evidence

Local Python 3.11 using candidate PYTHONPATH: initial 28 focused tests PASS; after ODT hardening and HTTP transplant 41 focused tests PASS; adjacent documents/search/acquisition/connectors/terminology-route regression 143 tests PASS (one existing Starlette deprecation warning). Ruff affected paths PASS; git diff --check PASS. Linux disposable PostgreSQL E2E not run locally due to resource gate (swap ~12.9 GiB; no live service interference). Production issues #133/#137 remain open.

Next: exact candidate CI, applicable independent review, owner-approved merge and original PR closure; then ref/worktree inventory and protected roadmap reconciliation. No force push, runtime change or branch deletion in this stage.
