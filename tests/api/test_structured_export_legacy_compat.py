"""Native ec6 compatibility only; synthetic service, no live billing or DB."""
from arvectum_data.api.service_mixins import collections
from test_structured_export_page_integrity import (
    CID, HEADERS, SnapshotFixture, client, endpoint, page, resource,
)

ADMIN = {"X-Arvectum-Key": "fixture-admin"}


class CompatibleFixture(SnapshotFixture):
    def __init__(self, pages):
        super().__init__(pages)
        self.old_calls = []
        self.usage_events = []

    def list_billing_catalogs(self, **kwargs):
        self.old_calls.append("billing")
        return []

    def usage_summary(self, **kwargs):
        self.old_calls.append("usage")
        return {"total_events": 0, "total_quantity": 0, "billable_quantity": 0, "buckets": []}

    def export_collection(self, collection_id, **kwargs):
        self.old_calls.append("legacy_export")
        return {"collection": {}, "include_content": False, "offset": 0,
                "limit": 100, "total_resources": 0, "has_more": False, "resources": []}

    def record_usage_event(self, **kwargs):
        self.usage_events.append(kwargs)


def test_additive_routes_preserve_billing_metering_and_auth(monkeypatch):
    monkeypatch.setattr(collections, "STRUCTURED_EXPORT_PAGE_SIZE", 2)
    rows = [resource("a")]
    platform = CompatibleFixture([page(rows, total=1), page(rows, total=1, limit=1)])
    with client(platform) as c:
        contract = c.get("/v1/contract", headers=HEADERS)
        assert contract.status_code == 200
        assert {"usage_metering", "billing_invoices", "structured_collection_export_v1"} <= set(contract.json()["capabilities"])
        for path in ("/v1/billing/catalogs", "/v1/usage/summary", f"/v1/collections/{CID}/export"):
            assert c.get(path, headers=HEADERS).status_code == 401
        assert platform.old_calls == []
        assert c.get(endpoint("manifest"), headers=ADMIN).status_code == 403
        assert c.get(endpoint("manifest"), headers={**HEADERS, "X-Arvectum-Consumer-Key": "wrong"}).status_code == 403
        manifest = c.get(endpoint("manifest"), headers=HEADERS)
        assert manifest.status_code == 200
        result = c.post(endpoint("batch"), headers=HEADERS, json={"resources": manifest.json()["resources"]})
        assert result.status_code == 200 and result.json()["resources"] == rows
        for path in ("/v1/billing/catalogs", "/v1/usage/summary", f"/v1/collections/{CID}/export"):
            assert c.get(path, headers=ADMIN).status_code == 200
    assert platform.old_calls == ["billing", "usage", "legacy_export"]
    assert not platform.usage_events
    assert len(platform.calls) == 2
