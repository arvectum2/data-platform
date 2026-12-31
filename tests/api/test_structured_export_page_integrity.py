"""Existing consumer export route, controlled page replay; no database or source."""

from contextlib import contextmanager
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from arvectum_data.api.app import create_app
from arvectum_data.api.config import Settings
from arvectum_data.api.service_mixins import collections
from arvectum_data.api.service_mixins.collections import (
    CollectionServiceMixin,
    _structured_digest,
)
from arvectum_data.api.service_support import CollectionAccessDenied

CID = "fixture:neutral-corpus"
HEADERS = {"X-Arvectum-Consumer": "ta", "X-Arvectum-Consumer-Key": "fixture-ta"}


def resource(rid, revision=1):
    return {
        "resource_id": rid,
        "canonical_uri": f"https://example.invalid/{rid}",
        "records": [{"record_id": f"{rid}-{revision}", "revision": revision}],
        "provenance": [{"source_ref": f"fixture:{rid}"}],
    }


def page(rows, *, total, offset=0, limit=2):
    return {
        "collection": {"collection_id": CID},
        "include_content": True,
        "offset": offset,
        "limit": limit,
        "total_resources": total,
        "has_more": offset + len(rows) < total,
        "resources": rows,
    }


class SnapshotFixture(CollectionServiceMixin):
    def __init__(self, pages):
        self.pages = iter(deepcopy(pages))
        self.calls = []

    @contextmanager
    def _structured_export_snapshot(self, deadline):
        yield object()

    def _export_page(
        self, session, collection_id, *, consumer, include_content, offset, limit, resource_ids=None
    ):
        self.calls.append((collection_id, consumer, include_content, offset, limit, resource_ids))
        if collection_id != CID or consumer != "ta":
            raise CollectionAccessDenied(collection_id)
        return next(self.pages)


def client(fixture):
    return TestClient(
        create_app(
            Settings(
                _env_file=None,
                environment="test",
                database_url="",
                internal_api_key="fixture-admin",
                consumer_api_keys={"ta": "fixture-ta", "other": "fixture-other"},
                consumer_tenants={"ta": "A", "other": "B"},
            ),
            platform_service=fixture,
        )
    )


def endpoint(suffix, cid=CID):
    return f"/v1/consumer/collections/{cid}/export/{suffix}"


@pytest.fixture(autouse=True)
def bounded_page(monkeypatch):
    monkeypatch.setattr(collections, "STRUCTURED_EXPORT_PAGE_SIZE", 2)


def test_manifest_batch_replay_exact_scope_and_generation():
    # SQL order is authoritative. Do not impose a second Python collation.
    rows = [resource("b"), resource("A"), resource("z", revision=2)]
    svc = SnapshotFixture([page(rows[:2], total=3), page(rows[2:], total=3, offset=2)])
    with client(svc) as c:
        result = c.get(endpoint("manifest"), headers=HEADERS)
    assert result.status_code == 200, result.text
    body = result.json()
    expected = [
        {"resource_id": row["resource_id"], "sha256": _structured_digest(row)} for row in rows
    ]
    assert body["resources"] == expected
    assert body["generation"] == _structured_digest(
        {k: v for k, v in body.items() if k != "generation"}
    )
    assert set(body) == {"schema", "collection_id", "resources", "generation"}
    assert svc.calls == [(CID, "ta", True, 0, 2, None), (CID, "ta", True, 2, 2, None)]

    batch_fixture = SnapshotFixture([page(rows[:2], total=2)])
    with client(batch_fixture) as c:
        result = c.post(endpoint("batch"), headers=HEADERS, json={"resources": expected[:2]})
    assert result.status_code == 200
    assert result.json() == {"collection_id": CID, "resources": rows[:2]}
    assert batch_fixture.calls == [(CID, "ta", True, 0, 2, ["b", "A"])]


def test_empty_collection_manifest_is_not_market_coverage():
    with client(SnapshotFixture([page([], total=0)])) as c:
        r = c.get(endpoint("manifest"), headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["resources"] == []
    assert set(r.json()) == {"schema", "collection_id", "resources", "generation"}


@pytest.mark.parametrize(
    "pages",
    [
        [None],
        [page([resource("a"), resource("a")], total=2)],
        [page([resource("a"), resource("b")], total=3), page([resource("b")], total=3, offset=2)],
        [page([resource("a"), resource("b")], total=4), page([resource("c")], total=3, offset=2)],
        [dict(page([resource("a")], total=1), collection={"collection_id": "foreign"})],
        [dict(page([resource("a")], total=1), include_content=False)],
        [dict(page([resource("a")], total=1), offset=1)],
        [dict(page([resource("a")], total=1), limit=3)],
        [dict(page([resource("a")], total=1), total_resources=True)],
        [dict(page([resource("a")], total=1), total_resources=10_001)],
        [dict(page([resource("a")], total=1), has_more=True)],
        [page([resource("a")], total=2)],
        [page([resource("")], total=1)],
        [page([resource("a" * 65)], total=1)],
    ],
)
def test_contradictory_pages_reject_manifest_without_partial_pins(pages):
    with client(SnapshotFixture(pages)) as c:
        r = c.get(endpoint("manifest"), headers=HEADERS)
    assert r.status_code == 409
    assert r.json() == {"detail": "structured export generation changed"}


def test_batch_rejects_foreign_page_even_if_resource_pin_matches():
    row = resource("a")
    pin = {"resource_id": "a", "sha256": _structured_digest(row)}
    foreign = dict(page([row], total=1, limit=1), collection={"collection_id": "foreign"})
    with client(SnapshotFixture([foreign])) as c:
        r = c.post(endpoint("batch"), headers=HEADERS, json={"resources": [pin]})
    assert r.status_code == 409
    assert r.json() == {"detail": "structured export generation changed"}


def test_identity_required_and_no_foreign_collection_output():
    svc = SnapshotFixture([])
    with client(svc) as c:
        assert c.get(endpoint("manifest")).status_code == 401
        assert not svc.calls
        assert c.get(endpoint("manifest", "foreign"), headers=HEADERS).status_code == 403
        other = {"X-Arvectum-Consumer": "other", "X-Arvectum-Consumer-Key": "fixture-other"}
        assert c.get(endpoint("manifest"), headers=other).status_code == 403
