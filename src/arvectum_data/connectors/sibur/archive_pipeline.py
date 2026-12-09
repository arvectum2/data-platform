from datetime import datetime, UTC
from pathlib import Path
import re
import stat
from .adapter import (
    SiburRecordProvider,
    SiburAttributeProvider,
    RawAsset,
    FieldSpec,
    MultiRecordExtractionEngine,
)
from .archive_parser import archive_page, archive_url

import hashlib
import json
import uuid
from sqlalchemy import select
from arvectum_data.storage.postgres.models import (
    CollectionRow,
    ResourceRow,
    DataRecordRow,
    ProvenanceRow,
)


def utc_stamp(value):
    d = datetime.fromisoformat(value)
    if d.utcoffset() is None:
        raise ValueError("naive observation timestamp")
    return d.astimezone(UTC).isoformat()


class ArchiveProvider(SiburRecordProvider):
    name = "sibur_public_archive"

    def __init__(self, body, category, page, observed_at):
        self.parsed = archive_page(body, category, page)
        self.category = category
        self.observed_at = utc_stamp(observed_at)

    def parent(self):
        p = self.parsed
        identity = stable(self.category, p.page, p.sha256, self.observed_at)
        return RawAsset(
            asset_id="sibur_public_archive:" + identity,
            source_url=archive_url(self.category, p.page),
            metadata={
                "category": self.category,
                "page": p.page,
                "last_page": p.last_page,
                "source_sha256": p.sha256,
                "observed_at": self.observed_at,
                "verification": "PUBLIC_SNAPSHOT_ONLY",
            },
        )


def safe_read(path, limit):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_size > limit:
        raise ValueError("unsafe archive file")
    data = path.read_bytes()
    if len(data) > limit:
        raise ValueError("oversize archive file")
    return data


def read_capture(root, category, page):
    root = Path(root)
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError("archive directory required")
    url = archive_url(category, page)
    r = json.loads(safe_read(root / f"p{page:05d}.json", 1_000_000))
    sha = r["sha256"]
    if (
        type(r["page"]) is not int
        or r["page"] != page
        or r["category"] != category
        or r["url"] != url
        or not re.fullmatch(r"[0-9a-f]{64}", sha)
        or r["file"] != f"p{page:05d}-{sha}.raw.json"
    ):
        raise ValueError("receipt scope mismatch")
    body = safe_read(root / r["file"], 4_000_000)
    if hashlib.sha256(body).hexdigest() != sha:
        raise ValueError("receipt digest mismatch")
    result = extract_archive(body, category, page, r["observed_at"])
    if (
        type(r["rows"]) is not int
        or len(result.records) != r["rows"]
        or type(r["last_page"]) is not int
        or result.asset.metadata["last_page"] != r["last_page"]
        or [x.values()["external_id"] for x in result.records] != r["ids"]
    ):
        raise ValueError("receipt record mismatch")
    return result


def encoded(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def stable(*parts):
    return hashlib.sha256(encoded(parts).encode()).hexdigest()


def extract_archive(body, category, page, observed_at):
    provider = ArchiveProvider(body, category, page, observed_at)
    fields = tuple(
        FieldSpec(k, required=k in {"external_id", "title"}) for k in provider.parsed.records[0]
    )
    engine = MultiRecordExtractionEngine(
        (provider,),
        (SiburAttributeProvider({f.key: f.key for f in fields}),),
    )
    return engine.extract(provider.parent(), fields)


def projection(collection_id, result):
    page = result.asset.metadata["page"]
    if (
        result.record_provider_errors
        or len(result.ready_record_ids) != len(result.records)
        or not result.records
    ):
        raise ValueError("unresolved archive extraction")
    digest = result.asset.metadata["source_sha256"]
    uri = "urn:arvectum:sibur:archive:" + stable(
        result.asset.metadata["category"], page, digest, result.asset.metadata["observed_at"]
    )
    rid = stable(collection_id, "sibur_public_archive", uri)
    meta = {
        **result.asset.metadata,
        "source_url": result.asset.source_url,
        "projection": "sibur_archive_v1",
    }
    resource = dict(
        resource_id=rid,
        collection_id=collection_id,
        source_type="sibur_public_archive",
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
                    "category": meta["category"],
                    "observed_at": meta["observed_at"],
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


def stage_capture(session, collection_id, expected_owner, root, category, page):
    # Internal trusted worker. Caller owns transaction and authority.
    collection = session.scalar(
        select(CollectionRow).where(CollectionRow.collection_id == collection_id).with_for_update()
    )
    if not expected_owner or collection is None or collection.owner != expected_owner:
        raise PermissionError("collection scope mismatch")

    resource, records, proofs = projection(collection_id, read_capture(root, category, page))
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


def persist_capture(factory, collection_id, expected_owner, root, category, page):
    with factory.begin() as session:
        return stage_capture(session, collection_id, expected_owner, root, category, page)
