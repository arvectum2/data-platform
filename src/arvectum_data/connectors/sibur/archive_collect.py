import base64
import hashlib
import shutil
from datetime import datetime, UTC
from .collector import locked
from .archive_pipeline import extract_archive, utc_stamp
from .archive_parser import archive_url, MAX_PAGES
from .archive_bridge import load_page, _scan_pinned, _import_locked
from .archive_stage import stage_result
from .sibur_parser import MAX_RESPONSE
from arvectum_data.acquisition import AcquisitionRequest, RenderMode, AcquisitionError
from arvectum_data.connectors.http import PublicHTTPTransport
from arvectum_data.connectors.policy import ConnectorExecutor
from arvectum_data.connectors.models import ConnectorPolicy
from arvectum_data.storage.atomic_json import write_atomic_json


def _validate_capture(cat, budget):
    archive_url(cat, 1)
    if type(budget) is not int or not 1 <= budget <= 100:
        raise ValueError("invalid page budget")


def _collect_locked(
    root,
    cat,
    *,
    budget=25,
    transport=None,
    executor=None,
    clock=lambda: datetime.now(UTC),
    free=lambda p: shutil.disk_usage(p).free,
):
    _validate_capture(cat, budget)
    transport = transport if transport is not None else PublicHTTPTransport(max_redirects=0)
    executor = (
        executor
        if executor is not None
        else ConnectorExecutor(ConnectorPolicy(max_attempts=1, min_interval_s=1.4))
    )

    def fetch(n):
        url = archive_url(cat, n)
        req = AcquisitionRequest(
            url=url,
            timeout_s=15,
            max_bytes=MAX_RESPONSE,
            render_mode=RenderMode.NEVER,
            headers={"X-Requested-With": "XMLHttpRequest", "User-Agent": "Mozilla/5.0"},
        )
        s = executor.run(lambda: transport.fetch(req))
        if (
            s.requested_url != url
            or s.final_url != url
            or s.status_code != 200
            or s.rendered
            or len(s.body) > MAX_RESPONSE
        ):
            raise ValueError("transport scope mismatch")
        return s.body

    saved, announced, pins = _scan_pinned(root, cat)
    pins = list(pins)

    def receipt(reason):
        return dict(
            category=cat,
            pages=saved,
            announced=announced,
            traversed=announced is not None and saved == announced,
            reason=reason,
            verification="PUBLIC_SNAPSHOT_ONLY",
        ), (saved, announced, tuple(pins))

    def stop():
        if (root / "STOP").exists():
            return "stopped"
        if free(root) < 15 * 1024**3:
            return "disk_reserve"

    if saved == announced:
        return receipt("archived_traversal")
    try:
        reason = stop()
        if reason:
            return receipt(reason)
        if saved and fetch(1) != load_page(root, cat, 1)[0]:
            return receipt("head_changed")
        for n in range(saved + 1, min(MAX_PAGES, saved + budget) + 1):
            reason = stop()
            if reason:
                return receipt(reason)
            body = fetch(n)
            stamp = utc_stamp(clock().isoformat())
            r = extract_archive(body, cat, n, stamp)
            if (
                r.record_provider_errors
                or not r.records
                or len(r.ready_record_ids) != len(r.records)
            ):
                raise ValueError("unresolved extraction")
            last = r.asset.metadata["last_page"]
            if announced is not None and last != announced:
                return receipt("pagination_changed")
            p = root / f"page-{n:05d}.json"
            if p.exists():
                raise ValueError("page exists")
            write_atomic_json(
                p,
                dict(
                    category=cat,
                    page=n,
                    sha256=hashlib.sha256(body).hexdigest(),
                    body=base64.b64encode(body).decode("ascii"),
                    observed_at=stamp,
                ),
            )
            announced = last
            saved = n
            from .archive_bridge import _load_pinned

            check_raw, check_result, digest = _load_pinned(root, cat, n)
            if check_raw != body or check_result.asset.metadata["observed_at"] != stamp:
                raise ValueError("published envelope changed")
            pins.append(digest)
            if saved == announced:
                break
    except (ValueError, OSError, AcquisitionError) as e:
        return receipt(type(e).__name__)
    return receipt("advertised_pages_traversed" if saved == announced else "bounded_partial")


def collect_archive(root, cat, **kwargs):
    _validate_capture(cat, kwargs.get("budget", 25))
    with locked(root) as root:
        capture, _ = _collect_locked(root, cat, **kwargs)
        return capture


def _commit_page(factory, collection_id, owner):
    def commit(result):
        with factory.begin() as s:
            stage_result(s, collection_id, owner, result)

    return commit


def import_db(root, cat, factory, collection_id, owner):
    with locked(root) as root:
        return _import_locked(root, cat, _commit_page(factory, collection_id, owner))


def run_pipeline(root, cat, factory, collection_id, owner, **kwargs):
    _validate_capture(cat, kwargs.get("budget", 25))
    with locked(root) as root:
        capture, generation = _collect_locked(root, cat, **kwargs)
        imported = None
        if capture["reason"] in {
            "bounded_partial",
            "archived_traversal",
            "advertised_pages_traversed",
        }:
            imported = _import_locked(
                root, cat, _commit_page(factory, collection_id, owner), generation
            )
        return dict(capture=capture, import_result=imported)
