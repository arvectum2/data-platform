import base64
import hashlib
import html
import json
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pytest
from arvectum_data.acquisition import PageSnapshot
from arvectum_data.connectors.models import ConnectorPolicy
from arvectum_data.connectors.policy import ConnectorExecutor
from arvectum_data.connectors.sibur import (
    archive_bridge,
    archive_collect,
    archive_pipeline,
    collector,
    storage,
)
from arvectum_data.connectors.sibur.archive_parser import CATEGORIES
from arvectum_data.connectors.sibur.sibur_parser import HEADERS
from arvectum_data.storage.atomic_json import write_atomic_json

CAT = "107"
STAMP = "2026-12-08T09:00:00+00:00"


def raw(n, last=2, title="Synthetic A"):
    row = [
        "7654321/99",
        title,
        "",
        "",
        "12.01.1999",
        "",
        "",
        "",
        "CONTACT_NAME_X",
        "CONTACT_PHONE_Y",
        "CONTACT_EMAIL_Z",
        CATEGORIES[CAT][1],
        "",
    ]
    table = (
        '<table class="table__table"><tr>'
        + "".join("<th>" + html.escape(x) + "</th>" for x in HEADERS)
        + "</tr>"
    )
    table += "<tr>" + "".join("<td>" + html.escape(x) + "</td>" for x in row) + "</tr></table>"
    pagination = f'<a class="pagination__items-item _current">{n}</a><a class="pagination__items-item">{last}</a>'
    return json.dumps({"content": table, "pagination": pagination}, ensure_ascii=False).encode()


class Fake:
    def __init__(self):
        self.calls = []

    def fetch(self, req):
        n = int(parse_qs(urlsplit(req.url).query)["PAGEN_1"][0])
        self.calls.append(n)
        return PageSnapshot(req.url, req.url, 200, "application/json", raw(n))


def executor():
    return ConnectorExecutor(ConnectorPolicy(max_attempts=1, min_interval_s=0))


def current(root):
    root.mkdir(mode=0o700)
    t = Fake()
    assert collector.collect(root, transport=t, executor=executor())["traversed"]
    assert t.calls == [1, 2]
    return root


def rewrite(root, kind):
    path = root / "page-002.json"
    item = json.loads(path.read_bytes())
    if kind == "digest":
        item["sha256"] = "0" * 64
    else:
        body = raw(2, last=3 if kind == "pagination" else 2, title="Synthetic B")
        item.update(body=base64.b64encode(body).decode(), sha256=hashlib.sha256(body).hexdigest())
    write_atomic_json(path, item)


@pytest.mark.parametrize("kind", ["body", "pagination", "digest"])
def test_current_generation_binding(tmp_path, kind):
    root = current(tmp_path / "current")
    path = root / "page-002.json"
    original = path.read_bytes()
    seen = []
    saved = {}

    def persist(factory, cid, owner, body, page):
        result = storage.projection(cid, body, page)
        rid = result[0]["resource_id"]
        assert saved.setdefault(rid, result) == result
        seen.append(page)
        if len(seen) == 1:
            rewrite(root, kind)
        return rid

    with patch.object(storage, "persist_page", persist):
        with pytest.raises(ValueError):
            storage.persist_archive(None, "fixture", "owner", root)
        assert seen == [1] and len(saved) == 1
        before = dict(saved)
        path.write_bytes(original)
        assert len(storage.persist_archive(None, "fixture", "owner", root)) == 2
        assert len(saved) == 2
        assert all(saved[k] == v for k, v in before.items())
        before = dict(saved)
        assert len(storage.persist_archive(None, "fixture", "owner", root)) == 2
        assert saved == before


def test_invalid_before_writes(tmp_path):
    root = current(tmp_path / "current")
    rewrite(root, "pagination")
    with patch.object(storage, "persist_page") as persist:
        with pytest.raises(ValueError):
            storage.persist_archive(None, "fixture", "owner", root)
        persist.assert_not_called()


def test_identity_and_archive_replay(tmp_path):
    root = tmp_path / "archive"
    root.mkdir(mode=0o700)
    t = Fake()
    kw = dict(
        transport=t,
        executor=executor(),
        clock=lambda: datetime.fromisoformat(STAMP),
        free=lambda p: 20 * 1024**3,
    )
    assert archive_collect.collect_archive(root, CAT, budget=1, **kw)["reason"] == "bounded_partial"
    assert archive_collect.collect_archive(root, CAT, **kw)["traversed"]
    saved = []
    assert archive_bridge.import_envelopes(root, CAT, saved.append)["complete"]
    assert len(saved) == 2
    archive = archive_pipeline.projection("fixture", saved[0])
    current_result = storage.projection("fixture", raw(1), 1)
    assert archive[0]["resource_id"] != current_result[0]["resource_id"]
    assert archive[1][0]["record_id"] != current_result[1][0]["record_id"]
    assert archive[2][0]["provenance_id"] != current_result[2][0]["provenance_id"]
    assert "CONTACT_NAME_X" not in repr((archive, current_result))
    before = t.calls.copy()
    assert archive_collect.collect_archive(root, CAT, **kw)["traversed"]
    assert t.calls == before
    with pytest.raises(ValueError):
        archive_collect.collect_archive(tmp_path / "missing", CAT, budget=0, **kw)
    assert not (tmp_path / "missing").exists()
