import hashlib
import json
import uuid

from sqlalchemy import select
from .adapter import extract_page
from .collector import locked, saved_pages, read_page
from arvectum_data.storage.postgres.models import (
    CollectionRow,
    ResourceRow,
    DataRecordRow,
    ProvenanceRow,
)


def encoded(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def stable(*parts):
    return hashlib.sha256(encoded(parts).encode()).hexdigest()


def checked_result(body, page):
    r = extract_page(body, page)
    if r.record_provider_errors or not r.records or len(r.ready_record_ids) != len(r.records):
        raise ValueError("unresolved extraction")
    return r


def projection(collection_id, body, page):
    result = checked_result(body, page)
    digest = result.asset.metadata["source_sha256"]
    uri = f"urn:arvectum:sibur_public:page:{page}:sha256:{digest}"
    rid = stable(collection_id, "sibur_public_snapshot", uri)
    meta = {
        **result.asset.metadata,
        "source_url": result.asset.source_url,
        "projection": "sibur_snapshot_v1",
        "observed_at": None,
    }
    resource = dict(
        resource_id=rid,
        collection_id=collection_id,
        source_type="sibur_public_snapshot",
        canonical_uri=uri,
        content_hash=digest,
        status="ready",
        metadata_json=meta,
    )
    records, proofs = [], []
    for row in result.records:
        record_id = stable(collection_id, row.record_id)
        empty_fields = sorted(
            key
            for key, decision in row.extraction.decisions.items()
            if decision.selected is not None
            and any(e.kind == "source_observed_empty" for e in decision.selected.evidence)
        )
        records.append(
            dict(
                record_id=record_id,
                resource_id=rid,
                document_id=None,
                record_type="source_observation",
                data_json=row.values(),
                revision=1,
                review_status="unreviewed",
                metadata_json={
                    "adapter_record_id": row.record_id,
                    "source_ref": row.boundary.source_ref,
                    "ordinal": row.boundary.ordinal,
                    "source_sha256": digest,
                    "source_observed_empty": empty_fields,
                },
            )
        )
        proofs.append(
            dict(
                provenance_id=str(
                    uuid.uuid5(uuid.NAMESPACE_URL, record_id + "|source_registry_row")
                ),
                resource_id=rid,
                record_id=record_id,
                source_ref=row.boundary.source_ref,
                document_id=None,
                chunk_id=None,
                excerpt=None,
                metadata_json=meta,
            )
        )
    return resource, records, proofs


def same(actual, expected):
    return all(encoded(getattr(actual, k)) == encoded(v) for k, v in expected.items())


def verify_rows(actual, expected, key):
    by_id = {getattr(r, key): r for r in actual}
    if set(by_id) != {r[key] for r in expected}:
        raise ValueError("stored observation set conflict")
    for row in expected:
        if not same(by_id[row[key]], row):
            raise ValueError("stored observation content conflict")


def stage_page(session, collection_id, expected_owner, body, page):
    # Internal trusted worker. Caller owns transaction and authority.
    collection = session.scalar(
        select(CollectionRow).where(CollectionRow.collection_id == collection_id).with_for_update()
    )
    if not expected_owner or collection is None or collection.owner != expected_owner:
        raise PermissionError("collection scope mismatch")

    resource, records, proofs = projection(collection_id, body, page)
    return _stage_projection(session, resource, records, proofs)


def _stage_projection(session, resource, records, proofs):
    rid = resource["resource_id"]
    existing = session.get(ResourceRow, rid)

    if existing is not None:
        if not same(existing, resource):
            raise ValueError("resource conflict")
        verify_rows(
            list(session.scalars(select(DataRecordRow).where(DataRecordRow.resource_id == rid))),
            records,
            "record_id",
        )
        verify_rows(
            list(session.scalars(select(ProvenanceRow).where(ProvenanceRow.resource_id == rid))),
            proofs,
            "provenance_id",
        )
        return rid

    session.add(ResourceRow(**resource))
    session.flush()
    session.add_all(DataRecordRow(**row) for row in records)
    session.flush()
    session.add_all(ProvenanceRow(**row) for row in proofs)
    session.flush()
    return rid


def persist_page(factory, collection_id, expected_owner, body, page):
    with factory.begin() as session:
        return stage_page(session, collection_id, expected_owner, body, page)


def validated_pages(root):
    count = saved_pages(root)
    if not count:
        raise ValueError("empty archive")
    pins = []
    for n in range(1, count + 1):
        body = read_page(root, n)
        result = checked_result(body, n)
        if result.asset.metadata["last_page"] != count:
            raise ValueError("incomplete archive")
        pins.append(hashlib.sha256(body).hexdigest())
    for n, digest in enumerate(pins, 1):
        body = read_page(root, n)
        if hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("current snapshot page changed after validation")
        yield n, body, digest


def persist_archive(factory, collection_id, expected_owner, root):
    with locked(root) as root:
        return tuple(
            persist_page(factory, collection_id, expected_owner, body, n)
            for n, body, _digest in validated_pages(root)
        )


def _capture_projection(collection_id, members):
    value = {
        "schema": "sibur_capture_membership_v1",
        "verification": "PUBLIC_SNAPSHOT_ONLY",
        "pages": members,
    }
    digest = hashlib.sha256(encoded(value).encode()).hexdigest()
    uri = "urn:arvectum:sibur_public:capture:sha256:" + digest
    rid = stable(collection_id, "sibur_public_capture", uri)
    record_id = stable(collection_id, rid, "source_capture_manifest")
    meta = {"projection": "sibur_capture_membership_v1", "verification": "PUBLIC_SNAPSHOT_ONLY"}
    resource = dict(
        resource_id=rid,
        collection_id=collection_id,
        source_type="sibur_public_capture",
        canonical_uri=uri,
        content_hash=digest,
        status="ready",
        metadata_json=meta,
    )
    record = dict(
        record_id=record_id,
        resource_id=rid,
        document_id=None,
        record_type="source_capture_manifest",
        data_json=value,
        revision=1,
        review_status="unreviewed",
        metadata_json=meta,
    )
    proof = dict(
        provenance_id=str(uuid.uuid5(uuid.NAMESPACE_URL, record_id + "|capture_membership")),
        resource_id=rid,
        record_id=record_id,
        document_id=None,
        chunk_id=None,
        source_ref=uri,
        excerpt=None,
        metadata_json=meta,
    )
    return resource, [record], [proof]


def persist_capture(factory, collection_id, expected_owner, root):
    """Atomically publish content membership; no claim of source-side snapshot isolation or capture time."""
    with locked(root) as root, factory.begin() as session:
        members = []
        for n, body, digest in validated_pages(root):
            rid = stage_page(session, collection_id, expected_owner, body, n)
            members.append({"page": n, "resource_id": rid, "source_sha256": digest})
        return _stage_projection(session, *_capture_projection(collection_id, members))
