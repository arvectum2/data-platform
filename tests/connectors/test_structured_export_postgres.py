from __future__ import annotations

import hashlib
import json
import os
import uuid
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from arvectum_data.api.app import create_app
from arvectum_data.api.config import Settings
from arvectum_data.api.service import DataPlatformService
from arvectum_data.api.service_mixins import collections
from arvectum_data.storage.postgres.models import (
    CollectionRow,
    DataRecordRow,
    ProvenanceRow,
    ResourceRow,
)

pytestmark = pytest.mark.postgres
HEADERS = {"X-Arvectum-Consumer": "ta", "X-Arvectum-Consumer-Key": "fixture-ta"}
ADMIN = {"X-Arvectum-Key": "fixture-admin"}


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def stage_record_fixture(session, collection_id, title):
    # The legacy ec6 server has no later SIBUR connector. Exercise exactly
    # its native record-only resources, records and provenance with synthetic
    # identity and no acquisition, avoiding a new product dependency.
    content_hash = digest({"title": title})
    rid = digest([collection_id, content_hash])
    record_id = digest([rid, "fixture"])
    session.add(ResourceRow(
        resource_id=rid, collection_id=collection_id,
        source_type="synthetic_record_only", canonical_uri="urn:fixture:" + rid,
        content_hash=content_hash, status="ready", metadata_json={"fixture": True},
    ))
    session.flush()
    session.add(DataRecordRow(
        record_id=record_id, resource_id=rid, record_type="source_observation",
        data_json={"title": title}, revision=1, review_status="unreviewed",
        metadata_json={"fixture": True},
    ))
    session.flush()
    session.add(ProvenanceRow(
        resource_id=rid, record_id=record_id, source_ref="urn:fixture:" + rid,
        metadata_json={"fixture": True},
    ))
    session.flush()


@pytest.fixture
def platform(monkeypatch):
    url = os.environ.get("ARVECTUM_DATA_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("isolated PostgreSQL test database required")
    parsed = urlsplit(url)
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.path in {"/review", "/arvectum_ci"}
    engine = create_engine(url)
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT current_database()")) in {"review", "arvectum_ci"}
    monkeypatch.setenv("ARVECTUM_DATA_DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    with engine.connect() as conn:
        assert (
            conn.scalar(text("SELECT version_num FROM alembic_version")) == "0014_async_ingest_jobs"
        )
    factory = sessionmaker(bind=engine)
    prefix = "structured-test-" + uuid.uuid4().hex
    ids = {k: prefix + ":" + k for k in ("allowed", "other", "unscoped", "wrong", "empty")}
    with factory.begin() as session:
        for k, policy in (
            ("allowed", {"tenant_id": "A", "allowed_consumers": ["ta"]}),
            ("other", {"tenant_id": "B", "allowed_consumers": ["other"]}),
            ("unscoped", {}),
            ("wrong", {"tenant_id": "B", "allowed_consumers": ["ta"]}),
            ("empty", {"tenant_id": "A", "allowed_consumers": ["ta"]}),
        ):
            session.add(
                CollectionRow(collection_id=ids[k], owner="dp", name=k, access_policy=policy)
            )
        session.flush()
        for i in range(3):
            stage_record_fixture(session, ids["allowed"], f"Synthetic {i}")
    cfg = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url="",
        internal_api_key="fixture-admin",
        consumer_api_keys={"ta": "fixture-ta", "other": "fixture-other"},
        consumer_tenants={"ta": "A", "other": "B"},
        embedding_provider="hashing",
        embedding_dimension=16,
    )
    service = DataPlatformService(cfg, session_factory=factory)
    try:
        with TestClient(create_app(cfg, platform_service=service)) as client:
            yield service, factory, client, ids
    finally:
        with factory.begin() as session:
            for cid in ids.values():
                row = session.get(CollectionRow, cid)
                if row is not None:
                    session.delete(row)
        engine.dispose()


def endpoint(cid, suffix):
    return f"/v1/consumer/collections/{cid}/export/{suffix}"


def manifest(client, cid):
    r = client.get(endpoint(cid, "manifest"), headers=HEADERS)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["schema"] == "structured_collection_generation_v1"
    assert digest({k: v for k, v in data.items() if k != "generation"}) == data["generation"]
    return data


def batch(client, cid, pins, status=200):
    r = client.post(endpoint(cid, "batch"), headers=HEADERS, json={"resources": pins})
    assert r.status_code == status, r.text
    if status == 200:
        data = r.json()
        assert data["collection_id"] == cid
        assert [
            {"resource_id": x["resource_id"], "sha256": digest(x)} for x in data["resources"]
        ] == pins
        return data["resources"]
    return r


def test_consumer_authority(platform):
    _, _, c, ids = platform
    path = endpoint(ids["allowed"], "manifest")
    assert c.get(path).status_code == 401
    assert c.get(path, headers=ADMIN).status_code == 403
    assert c.get(path, headers={**HEADERS, "X-Arvectum-Consumer-Key": "wrong"}).status_code == 403
    for name in ("other", "unscoped", "wrong"):
        assert c.get(endpoint(ids[name], "manifest"), headers=HEADERS).status_code == 403
    pins = manifest(c, ids["allowed"])["resources"]
    for name in ("other", "unscoped", "wrong"):
        batch(c, ids[name], pins, 403)
    assert c.get(f"/v1/collections/{ids['allowed']}/export", headers=HEADERS).status_code == 401
    assert c.get(f"/v1/collections/{ids['allowed']}/export", headers=ADMIN).status_code == 200
    assert c.delete(f"/v1/collections/{ids['allowed']}", headers=HEADERS).status_code == 401
    assert c.post("/v1/collections", headers=HEADERS, json={}).status_code == 401
    contract = c.get("/v1/contract", headers=HEADERS)
    assert contract.status_code == 200
    assert "structured_collection_export_v1" in contract.json()["capabilities"]
    rows = batch(c, ids["allowed"], pins)
    assert "CONTACT_NAME_X" not in repr(rows)
    assert all(r["records"][0]["record_id"] == r["provenance"][0]["record_id"] for r in rows)


def test_repeatable_read_manifest(platform, monkeypatch):
    svc, factory, c, ids = platform
    cid = ids["allowed"]
    original = manifest(c, cid)
    monkeypatch.setattr(collections, "STRUCTURED_EXPORT_PAGE_SIZE", 2)
    real = svc._export_page
    calls = []

    def interleave(session, *args, **kw):
        assert session.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        assert session.scalar(text("SHOW transaction_read_only")) == "on"
        result = real(session, *args, **kw)
        calls.append(kw["offset"])
        if len(calls) == 1:
            with factory.begin() as writer:
                stage_record_fixture(writer, cid, "Concurrent insert")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(svc, "_export_page", interleave)
        assert manifest(c, cid) == original
    assert calls == [0, 2]
    assert len(manifest(c, cid)["resources"]) == 4
    assert len(batch(c, cid, original["resources"])) == 3


@pytest.mark.parametrize(
    "model,field",
    [
        (DataRecordRow, "data_json"),
        (ProvenanceRow, "metadata_json"),
        (ResourceRow, "metadata_json"),
    ],
)
def test_same_count_mutation_rejected(platform, model, field):
    _, factory, c, ids = platform
    cid = ids["allowed"]
    pins = manifest(c, cid)["resources"]
    original = batch(c, cid, pins)
    rid = pins[1]["resource_id"]
    with factory.begin() as session:
        row = session.scalars(select(model).where(model.resource_id == rid)).first()
        before = getattr(row, field)
        setattr(row, field, {**before, "synthetic_change": True})
    batch(c, cid, pins, 409)
    with factory.begin() as session:
        row = session.scalars(select(model).where(model.resource_id == rid)).first()
        setattr(row, field, before)
    assert batch(c, cid, pins) == original


def test_missing_and_invalid_pins(platform):
    _, factory, c, ids = platform
    cid = ids["allowed"]
    pins = manifest(c, cid)["resources"]
    assert manifest(c, ids["empty"])["resources"] == []
    batch(c, cid, [pins[0], pins[0]], 400)
    batch(c, cid, [], 422)
    batch(c, cid, [{**pins[0], "sha256": "bad"}], 422)
    batch(c, cid, [{**pins[0], "sha256": "0" * 64}], 409)
    with factory.begin() as session:
        session.delete(session.get(ResourceRow, pins[0]["resource_id"]))
    batch(c, cid, pins, 409)


@pytest.mark.parametrize("offset,limit", [(-1, 1), (0, 0), (0, 1001)])
def test_legacy_bounds_before_database(platform, monkeypatch, offset, limit):
    svc, _, _, ids = platform

    def forbidden():
        pytest.fail("invalid legacy export reached database")

    monkeypatch.setattr(svc, "_require_factory", forbidden)
    with pytest.raises(ValueError):
        svc.export_collection(ids["allowed"], offset=offset, limit=limit)


@pytest.mark.parametrize(
    "model,field",
    [
        (ResourceRow, "metadata_json"),
        (DataRecordRow, "data_json"),
        (ProvenanceRow, "metadata_json"),
    ],
)
def test_byte_budget_before_orm_materialization(platform, model, field):
    from sqlalchemy import event

    _, factory, client, ids = platform
    cid = ids["allowed"]
    pins = manifest(client, cid)["resources"]
    rid = pins[0]["resource_id"]
    with factory.begin() as session:
        row = session.scalars(select(model).where(model.resource_id == rid)).first()
        setattr(row, field, {"oversized": "x" * (collections.STRUCTURED_EXPORT_MAX_DB_BYTES + 1)})
    statements = []

    def witness(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.lower().split()))

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", witness)
    try:
        r = client.get(endpoint(cid, "manifest"), headers=HEADERS)
        assert r.status_code == 400 and "byte limit" in r.text
        batch(client, cid, pins, 400)
    finally:
        event.remove(engine, "before_cursor_execute", witness)
    assert any("row_to_json(" + model.__tablename__ in sql for sql in statements)
    assert not any(
        sql.startswith("select " + model.__tablename__ + ".") and "metadata" in sql
        for sql in statements
    ), statements


@pytest.mark.parametrize("kind", ["manifest", "batch"])
def test_whole_operation_deadline(platform, monkeypatch, kind):
    from types import SimpleNamespace

    svc, _, client, ids = platform
    cid = ids["allowed"]
    pins = manifest(client, cid)["resources"]
    now = [0.0]
    original = svc._export_page

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        now[0] = collections.STRUCTURED_EXPORT_MAX_SECONDS + 1
        return result

    monkeypatch.setattr(collections, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(svc, "_export_page", delayed)
    if kind == "manifest":
        r = client.get(endpoint(cid, kind), headers=HEADERS)
        assert r.status_code == 400 and "deadline" in r.text
    else:
        r = batch(client, cid, pins, 400)
        assert "deadline" in r.text


@pytest.mark.parametrize("scope", ["allowed", "other", "unscoped", "wrong"])
@pytest.mark.parametrize("large", [False, True])
@pytest.mark.parametrize("kind", ["manifest", "batch"])
def test_f06_acl_before_collection_size(platform, scope, large, kind):
    from sqlalchemy import event

    _, factory, client, ids = platform
    pins = manifest(client, ids["allowed"])["resources"]
    cid = ids[scope]
    if large:
        with factory.begin() as session:
            session.get(CollectionRow, cid).retention_policy = {
                "fixture": "x" * (collections.STRUCTURED_EXPORT_MAX_DB_BYTES + 1)
            }
    statements = []

    def witness(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.lower().split()))

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", witness)
    try:
        if kind == "manifest":
            response = client.get(endpoint(cid, kind), headers=HEADERS)
        else:
            response = client.post(endpoint(cid, kind), headers=HEADERS, json={"resources": pins})
    finally:
        event.remove(engine, "before_cursor_execute", witness)
    expected = 403 if scope != "allowed" else (400 if large else 200)
    assert response.status_code == expected, response.text
    acl = [
        i
        for i, sql in enumerate(statements)
        if "case when" in sql and "dp_collections.access_policy" in sql
    ]
    budget = [i for i, sql in enumerate(statements) if "row_to_json(dp_collections" in sql]
    full = [
        i
        for i, sql in enumerate(statements)
        if sql.startswith("select dp_collections.") and "dp_collections.retention_policy" in sql
    ]
    assert acl, statements
    if scope != "allowed":
        assert response.json()["detail"] == "collection access denied"
        assert not budget and not full, statements
        assert not any(
            "dp_resources" in sql or "dp_records" in sql or "dp_provenance" in sql
            for sql in statements
        )
    else:
        assert budget and acl[0] < budget[0], statements
        if large:
            assert not full and "byte limit" in response.text
        else:
            assert full and budget[0] < full[0], statements


@pytest.mark.parametrize("kind", ["manifest", "batch"])
def test_f06_oversized_acl_fails_closed(platform, kind):
    from sqlalchemy import event

    _, factory, client, ids = platform
    cid = ids["allowed"]
    pins = manifest(client, cid)["resources"]
    with factory.begin() as session:
        session.get(CollectionRow, cid).access_policy = {
            "tenant_id": "A",
            "allowed_consumers": ["ta"],
            "fixture": "x" * (collections.STRUCTURED_EXPORT_MAX_DB_BYTES + 1),
        }
    statements = []

    def witness(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.lower().split()))

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", witness)
    try:
        if kind == "manifest":
            response = client.get(endpoint(cid, kind), headers=HEADERS)
        else:
            response = client.post(endpoint(cid, kind), headers=HEADERS, json={"resources": pins})
    finally:
        event.remove(engine, "before_cursor_execute", witness)
    assert response.status_code == 403 and response.json()["detail"] == "collection access denied"
    assert any("case when" in sql and "dp_collections.access_policy" in sql for sql in statements)
    assert not any(
        "row_to_json(dp_collections" in sql
        or "dp_collections.retention_policy" in sql
        or "dp_resources" in sql
        for sql in statements
    )
