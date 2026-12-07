# Residual source disposition — repository audit R9

Base main: 3b517536e3fa74943a443f80fa52cc96692ea03c. PR141–145 integrated; exact main CI 47793486749 PASS. No native source status changes. This ledger records source disposition and outstanding engineering work, not release or deletion authorization.

| Original head | Disposition |
|---|---|
| 38322fd5f1cbec2d377c478d9980cae2382366a0 | Canonical development checkout: old Gemma reasoning-on proposal is not accepted. Current reasoning-off and idle-sleep policy retained; actual runtime configuration is outside this audit. |
| d2d95c2474a5cdc9e801589cbc6c3845e7161c9a | First two DTR commits integrated in PR145. Remaining 08c9b33 and d2d95c2 preserved; see PDF boundary below. |
| c09a10d6d306bcfc8928cfe96596a824d6c6390e | Current threadpool routes and slow-upload/health regression supersede exact-release backport behavior; preserve old release checkpoint and rollback provenance. |
| 7782d23e17ac907dcb829952c3540e9c16810567 | Current opt-in bounded process-local embedding cache covers collection isolation and persistence of vectors for new sources. Persistent DB lookup, explicit collection allowlist and cross-restart reuse performance are separate proposals, not accepted; original isolated provenance criteria retained. |
| 683118e85619fb30a22caab25ea8aa1548cda9d8 | Historical 3.12 policy guard superseded by current 3.14 default and 3.11–3.15 CI matrix; current-policy regression restored. No runtime switch. |
| 03b0371ec2f74c33732a2a8ecad4812f55fb2ed2 | Original decomposition baseline patch-equivalent; current technical facade retains all historical technical method names through owning definitions or relocated helper aliases. Six relocated names: credential cipher in connector_credentials; three payload/metadata helpers in access_payloads; two dedupe helpers in search_hit_policy. Name coverage is not semantic equivalence. Commercial usage/billing excluded by owner decision; preserve original branch history without blind merge. |
| cae97258a35c19f76cd2752e917b7610e2d15409 | Patch equivalent and dependency policy file byte-identical. Archive-only retirement eligible after local environment/artifact disposition. |
| 92f5ebc897c1c734ce5a710c88bfe4b6472b034b | ODT behavior superseded by PR141 with stronger DTD handling; original checkpoint and quality document byte-identical. Archive-only retirement eligible after evidence/archive gates. |
| 8e87a5f387b26f88a89d1656c8c3863496ec448c | Patch equivalent; newer locked resolution supersedes old NumPy refresh. Preserve original checkpoint and environment evidence; separate retirement. |

All nine exact source patches and complete Git history restored in a separate bare repository. Frozen private manifest SHA256: 618b303261d531a62dde3bd48cada53d210621aea365eeecc19a509555db8109. This document does not authorize physical deletion of refs/worktrees.

## Neutral pinned-PDF review: proposed technical contract, not implementation

Original generic pinned PDF review 08c9b33: six original synthetic tests passed against the newer main in a private archive (large PDF, wrong digest, page/byte ceilings, blank pages and truncation). Preserve native extraction and exact page coverage. Do not infer authenticity from correlation hashes or equate native text with OCR completeness, active revision or index permission.

Original worker d2d95c2 parses `arvectum.saved-44fz-rar-review/1`, procurement registry numbers and consumer-specific inventory/disposition semantics. Do not merge this worker unchanged into DP. Tender Agent owns procurement admission, archive/revision authenticity and index authorization. No cross-repository mutation or consumer migration has been performed.

Proposed DP interface accepts an exact member byte stream, expected SHA256 and opaque caller correlation identifiers; no registry number, purchase, price, procurement state or consumer-specific schema. Validate bounded request header, input type, digest and byte ceiling before parser admission; reject duplicate/unknown protocol keys and invalid bounds. Return only typed receipt metadata (source hash, observed page numbers, unresolved pages, truncation, native completeness, optional text digest/count); no text/path/exception content in worker output, no storage/network/OCR/VLM/index authorization. A receipt must never grant authority.

Isolation is a mandatory precondition, not a best-effort option: separately owned process with bounded CPU, address-space/physical memory and wall-clock timeout, bounded output, no inherited credentials or network, no uncontrolled descendants, cleanup on every failure. Linux and macOS each require independently verified isolation witnesses. If a host cannot prove containment, refuse execution; a page count or file-size limit alone is insufficient. Exact numerical ceilings are proposals pending measured qualification. No new public HTTP endpoint.

Acceptance requires synthetic complete/partial/blank/encrypted/malformed PDF, identity mismatch, over-budget input, truncation, malformed/duplicate header, CPU/memory/wall-clock exhaustion, bounded receipt and cleanup on both supported hosts. No real document processing or operational admission is implied. This is a distinct future engineering task, not a blocker to source conservation.

## Security and audit boundary

R9 checks cover all tracked Python source modules, expanded Ruff, local synthetic regression, exact CI, dependency lock integrity and OSV query of 99 external package/version pairs (no matches on 2026-12-07), plus reachable-blob token-shape heuristic and git fsck. These are bounded results. Dependabot alerts are disabled; Code Scanning has no analysis; no settings changed. Comprehensive vulnerability analysis of application code, dynamic security tests and future advisory monitoring require separate gates. Open operational SLO issues 133/137, 27 native source requirements, live consumer/model acceptance and version/cutover remain unresolved.
