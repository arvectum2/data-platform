# Collection lifecycle controls

Collection lifecycle is internal-key protected and fail-safe by default.

## Retention policy

Collection creation accepts an optional retention policy with max_age_days from
1 to 36500. The policy is stored on the collection and is the authority for
manual retention pruning.

POST /v1/collections/{collection_id}/retention/prune defaults to dry_run=true.
It matches resources whose last_seen_at is older than the configured cutoff.
Only dry_run=false deletes matched resources. Resource deletion cascades through
owned documents, chunks, embeddings, records, provenance, feedback and refresh
history through the existing foreign-key model. Global canonical entities are
not deleted; source references that use SET NULL retain their shared entity.

Retention pruning is currently operator/API initiated. There is no automatic
background TTL executor yet.

## Export

GET /v1/collections/{collection_id}/export returns a bounded, paginated export
of collection-owned resources with documents, chunks, structured records and
provenance. offset defaults to 0 and limit defaults to 100, with a maximum of
1000 resources per response.

Content is opt-in. By default document text, chunk text and structured record
data are omitted while identifiers, hashes, titles, metadata and provenance
remain available. include_content=true explicitly includes those content
fields.

Embedding vectors are not exported: they are reproducible derived data and can
be regenerated from source/chunk content plus the recorded embedding contract.
Shared/global entity graph rows are not automatically exported because they can
span collections.

## Hard deletion

DELETE /v1/collections/{collection_id} is non-destructive unless confirm=true is
provided. Without confirmation it returns the owned resource/document/chunk/
embedding counts that would be removed.

With confirm=true the collection row is deleted and PostgreSQL foreign-key
rules cascade collection-owned data. Cross-collection entity references use
SET NULL rather than deleting shared canonical entities.

These controls are additive to the existing memory-specific deletion boundary.

## Consumer structured collection generation

The existing authenticated structured export is a read-side contract for
record-only collections (not procurement-specific, and not an alternate
registry). SDK 0.5 exposes:
- `GET /v1/consumer/collections/{collection_id}/export/manifest`: within one
  read-only repeatable-read PostgreSQL snapshot, publish
  `structured_collection_generation_v1` with exact collection ID, ordered
  unique resource IDs + SHA-256 pins and the generation SHA-256.
- `POST /v1/consumer/collections/{collection_id}/export/batch`: retrieve
  at most 100 selected pins in manifest order; exact returned resource
  identity and canonical digest must match the request. Both calls retain
  existing authenticated consumer and collection/tenant enforcement.

The manifest verifies full pagination **of that collection snapshot only**:
every page's collection, content flag, exact offset/limit, stable bounded
total, page length and continuation are coherent; resource IDs are valid
and unique across the generation. Preserve database canonical ordering;
do not re-sort IDs under a different collation. Contradictory metadata,
duplicate identities or a changed selection is a 409 generation change
with no partial manifest. Batch checks the same projection before matching
pins. Consumers must not mark a batch or partial read as a complete export.

TA and AMC may reuse this existing neutral identity/provenance contract for
an already admitted source collection after appropriate qualification.
There is deliberately no external market/source coverage field in this
schema. An empty collection, a valid manifest and a fully received export
do not establish that an external source, publication window, procurement
law or all regions were observed. TA retains authoritative source/edition,
lot aliases, collection-window receipts, coverage/unknown and owner
decision semantics. No new source call, DB, scheduler, schema or registry
write is introduced by this page integrity check.

Source-only synthetic HTTP replay tests exercise exact generation/batch,
empty snapshot, duplicates, contradictory totals/continuation/scope,
malformed identities and authenticated fixture denial. The real PostgreSQL
ACL/snapshot gate remains its earlier separate contract; no actual
production source or live DB is exercised here.
