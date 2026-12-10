import base64
import hashlib
import os
import uuid
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from arvectum_data.connectors.sibur import storage
from arvectum_data.storage.atomic_json import write_atomic_json
from arvectum_data.storage.postgres.models import (
    CollectionRow,
    DataRecordRow,
    DocumentRow,
    ProvenanceRow,
    ResourceRow,
)
from test_sibur_g import raw


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def db(request, monkeypatch):
    url = (
        os.environ.get("ARVECTUM_DATA_TEST_DATABASE_URL", "") if request.param == "postgres" else ""
    )
    if request.param == "postgres" and not url:
        pytest.skip("isolated PostgreSQL test database required")
    if url:
        parsed = urlsplit(url)
        assert parsed.hostname in {"127.0.0.1", "localhost"}
        assert parsed.path in {"/review", "/arvectum_ci"}
    engine = create_engine(url or "sqlite://")
    if url:
        with engine.connect() as con:
            assert con.scalar(text("select current_database()")) == parsed.path[1:]
            version = int(con.scalar(text("show server_version_num")))
            assert version // 10000 in {17, 19}
        monkeypatch.setenv("ARVECTUM_DATA_DATABASE_URL", url)
        command.upgrade(Config("alembic.ini"), "head")
        with engine.connect() as con:
            assert (
                con.scalar(text("select version_num from alembic_version"))
                == "0014_async_ingest_jobs"
            )
    else:
        for table in (CollectionRow, ResourceRow, DocumentRow, DataRecordRow, ProvenanceRow):
            table.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    cid = "capture-test:" + uuid.uuid4().hex
    with factory.begin() as session:
        session.add(CollectionRow(collection_id=cid, owner="dp", name="fixture"))
    try:
        yield factory, cid
    finally:
        if url:
            with factory.begin() as session:
                row = session.get(CollectionRow, cid)
                if row is not None:
                    session.delete(row)
        engine.dispose()


def page(root, n, body):
    write_atomic_json(
        root / f"page-{n:03d}.json",
        {
            "page": n,
            "sha256": hashlib.sha256(body).hexdigest(),
            "body": base64.b64encode(body).decode(),
        },
    )


def capture(root, bodies):
    root.mkdir(mode=0o700)
    for n, body in enumerate(bodies, 1):
        page(root, n, body)
    return root


def counts(factory, cid):
    with factory() as session:
        ids = select(ResourceRow.resource_id).where(ResourceRow.collection_id == cid)
        return tuple(
            session.scalar(
                select(func.count()).select_from(model).where(model.resource_id.in_(ids))
            )
            for model in (ResourceRow, DataRecordRow, ProvenanceRow)
        )


def members(factory, rid):
    with factory() as session:
        record = session.scalar(select(DataRecordRow).where(DataRecordRow.resource_id == rid))
        resource = session.get(ResourceRow, rid)
        assert record.record_type == "source_capture_manifest"
        assert (
            hashlib.sha256(storage.encoded(record.data_json).encode()).hexdigest()
            == resource.content_hash
        )
        return record.data_json["pages"]


def test_shared_pages_and_replay(db, tmp_path):
    factory, cid = db
    first = raw(1, title="A")
    a = capture(tmp_path / "a", [first, raw(2, title="B")])
    b = capture(tmp_path / "b", [first, raw(2, title="C")])
    old = storage.persist_archive(factory, cid, "dp", a)
    assert counts(factory, cid) == (2, 2, 2)
    aid = storage.persist_capture(factory, cid, "dp", a)
    assert counts(factory, cid) == (3, 3, 3)
    assert storage.persist_capture(factory, cid, "dp", a) == aid
    assert counts(factory, cid) == (3, 3, 3)
    bid = storage.persist_capture(factory, cid, "dp", b)
    assert aid != bid and counts(factory, cid) == (5, 5, 5)
    ma, mb = members(factory, aid), members(factory, bid)
    assert [x["resource_id"] for x in ma] == list(old)
    assert ma[0] == mb[0] and ma[1] != mb[1]
    assert ma[0]["source_sha256"] == hashlib.sha256(first).hexdigest()


def test_atomic_rollback_and_conflicts(db, tmp_path, monkeypatch):
    factory, cid = db
    root = capture(tmp_path / "a", [raw(1), raw(2)])
    real = storage.stage_page

    def interleave(session, collection_id, owner, body, n):
        rid = real(session, collection_id, owner, body, n)
        if n == 1:
            page(root, 2, raw(2, title="Changed"))
        return rid

    with monkeypatch.context() as m:
        m.setattr(storage, "stage_page", interleave)
        with pytest.raises(ValueError, match="changed after validation"):
            storage.persist_capture(factory, cid, "dp", root)
    assert counts(factory, cid) == (0, 0, 0)
    incomplete = capture(tmp_path / "partial", [raw(1)])
    with pytest.raises(ValueError, match="incomplete"):
        storage.persist_capture(factory, cid, "dp", incomplete)
    with pytest.raises(PermissionError):
        storage.persist_capture(factory, cid, "wrong", root)
    assert counts(factory, cid) == (0, 0, 0)
    rid = storage.persist_capture(factory, cid, "dp", root)
    with factory.begin() as session:
        rec = session.scalar(select(DataRecordRow).where(DataRecordRow.resource_id == rid))
        rec.data_json = {**rec.data_json, "corrupt": True}
    with pytest.raises(ValueError, match="content conflict"):
        storage.persist_capture(factory, cid, "dp", root)
    assert counts(factory, cid) == (3, 3, 3)
