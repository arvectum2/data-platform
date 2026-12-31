import copy
import hashlib
import json

import httpx
import pytest
from arvectum_data_client import (
    DataPlatformAuthenticationError,
    DataPlatformClient,
    DataPlatformConflictError,
    DataPlatformError,
)

CID = "fixture:registry"


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


@pytest.fixture
def fixture():
    rows = [
        {
            "resource_id": f"r{i}",
            "records": [{"data": {"title": "Закупка", "value": i}}],
            "provenance": [{"source_ref": "synthetic"}],
        }
        for i in range(3)
    ]
    pins = [{"resource_id": r["resource_id"], "sha256": digest(r)} for r in rows]
    manifest = {
        "schema": "structured_collection_generation_v1",
        "collection_id": CID,
        "resources": pins,
    }
    manifest["generation"] = digest(manifest)
    state = {"mode": "ok", "calls": 0}

    def handler(req):
        assert req.headers["X-Arvectum-Consumer"] == "fixture"
        assert req.headers["X-Arvectum-Consumer-Key"] == "fixture-key"
        assert "X-Arvectum-Key" not in req.headers
        state["calls"] += 1
        mode = state["mode"]
        if mode == "revoked":
            return httpx.Response(403, json={"detail": "denied"})
        if mode == "conflict":
            return httpx.Response(409, json={"detail": "generation changed"})
        if req.method == "GET":
            assert req.url.path == f"/v1/consumer/collections/{CID}/export/manifest"
            data = copy.deepcopy(manifest)
            if mode == "manifest_digest":
                data["generation"] = "0" * 64
            if mode == "manifest_duplicate":
                data["resources"].append(data["resources"][-1])
            if mode == "manifest_scope":
                data["collection_id"] = "other"
            if mode == "manifest_order":
                data["resources"].reverse()
            return httpx.Response(200, json=data)
        assert (
            req.method == "POST" and req.url.path == f"/v1/consumer/collections/{CID}/export/batch"
        )
        assert json.loads(req.content) == {"resources": pins[:2]}
        data = {"collection_id": CID, "resources": copy.deepcopy(rows[:2])}
        if mode == "batch_missing":
            data["resources"].pop()
        if mode == "batch_order":
            data["resources"].reverse()
        if mode == "batch_mutation":
            data["resources"][0]["records"][0]["data"]["title"] = "changed"
        if mode == "batch_provenance":
            data["resources"][0]["provenance"][0]["source_ref"] = "changed"
        if mode == "batch_scope":
            data["collection_id"] = "other"
        return httpx.Response(200, json=data)

    with httpx.Client(
        base_url="http://fixture.invalid", transport=httpx.MockTransport(handler)
    ) as http:
        c = DataPlatformClient(
            base_url="http://fixture.invalid",
            consumer="fixture",
            consumer_key="fixture-key",
            client=http,
        )
        yield c, rows, pins, manifest, state, http


def test_manifest(fixture):
    c, _, _, manifest, _, _ = fixture
    assert c.structured_export_manifest(CID) == manifest


def test_batch(fixture):
    c, rows, pins, _, _, _ = fixture
    assert c.structured_export_batch(CID, pins[:2]) == rows[:2]


@pytest.mark.parametrize(
    "mode", ["manifest_digest", "manifest_duplicate", "manifest_scope", "manifest_order"]
)
def test_invalid_manifest(fixture, mode):
    c, _, _, _, state, _ = fixture
    state["mode"] = mode
    with pytest.raises(DataPlatformError):
        c.structured_export_manifest(CID)


@pytest.mark.parametrize(
    "mode", ["batch_missing", "batch_order", "batch_mutation", "batch_provenance", "batch_scope"]
)
def test_invalid_batch(fixture, mode):
    c, _, pins, _, state, _ = fixture
    state["mode"] = mode
    with pytest.raises(DataPlatformError):
        c.structured_export_batch(CID, pins[:2])


def test_revocation(fixture):
    c, _, _, _, state, _ = fixture
    state["mode"] = "revoked"
    with pytest.raises(DataPlatformAuthenticationError):
        c.structured_export_manifest(CID)


def test_conflict(fixture):
    c, _, pins, _, state, _ = fixture
    state["mode"] = "conflict"
    with pytest.raises(DataPlatformConflictError):
        c.structured_export_batch(CID, pins[:2])


@pytest.mark.parametrize("cid", ["../other", "a/b", "a%2Fb", "a?b", "", None])
def test_invalid_collection(fixture, cid):
    c, _, _, _, state, _ = fixture
    with pytest.raises(ValueError):
        c.structured_export_manifest(cid)
    assert state["calls"] == 0


@pytest.mark.parametrize("kind", ["duplicates", "too_many", "bad_digest", "empty"])
def test_invalid_pins(fixture, kind):
    c, _, pins, _, state, _ = fixture
    bad = {
        "duplicates": pins[:1] * 2,
        "too_many": pins * 34,
        "bad_digest": [{**pins[0], "sha256": "bad"}],
        "empty": [],
    }[kind]
    with pytest.raises((ValueError, DataPlatformError)):
        c.structured_export_batch(CID, bad)
    assert state["calls"] == 0


def test_no_credentials(fixture):
    _, _, _, _, state, http = fixture
    c = DataPlatformClient(base_url="http://fixture.invalid", client=http)
    with pytest.raises(DataPlatformError):
        c.structured_export_manifest(CID)
    assert state["calls"] == 0


def test_consumer_only_contract_discovery():
    def handler(req):
        assert req.url.path == "/v1/contract"
        assert req.headers["X-Arvectum-Consumer"] == "ta"
        assert req.headers["X-Arvectum-Consumer-Key"] == "fixture-key"
        assert "X-Arvectum-Key" not in req.headers
        return httpx.Response(
            200, json={"version": "1.0", "capabilities": ["structured_collection_export_v1"]}
        )

    with httpx.Client(
        base_url="http://fixture.invalid", transport=httpx.MockTransport(handler)
    ) as http:
        sdk = DataPlatformClient(
            base_url="http://fixture.invalid",
            consumer="ta",
            consumer_key="fixture-key",
            client=http,
        )
        assert "structured_collection_export_v1" in sdk.require_contract()["capabilities"]
