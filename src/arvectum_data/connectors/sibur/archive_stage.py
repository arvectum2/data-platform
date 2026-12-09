from .archive_pipeline import (
    select,
    CollectionRow,
    ResourceRow,
    DataRecordRow,
    ProvenanceRow,
    projection,
    same,
    verify_rows,
)


def stage_result(session, collection_id, expected_owner, result):
    # Internal trusted worker. Caller owns transaction and authority.
    collection = session.scalar(
        select(CollectionRow).where(CollectionRow.collection_id == collection_id).with_for_update()
    )
    if not expected_owner or collection is None or collection.owner != expected_owner:
        raise PermissionError("collection scope mismatch")

    resource, records, proofs = projection(collection_id, result)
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
