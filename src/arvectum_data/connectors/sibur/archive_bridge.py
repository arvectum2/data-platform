import base64
import hashlib
import json
import re
import os
from pathlib import Path
from .collector import locked, safe_file
from .archive_pipeline import extract_archive, utc_stamp
from .archive_parser import MAX_PAGES, archive_url
from .sibur_parser import MAX_RESPONSE


def _load_pinned(root, cat, n):
    archive_url(cat, n)
    path = Path(root) / f"page-{n:05d}.json"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not safe_file(os.fstat(f.fileno())):
            raise ValueError("unsafe page")
        data = f.read(MAX_RESPONSE * 2 + 1)
    if len(data) > MAX_RESPONSE * 2:
        raise ValueError("oversize envelope")
    d = json.loads(data)
    if (
        set(d) != {"category", "page", "sha256", "body", "observed_at"}
        or d["category"] != cat
        or type(d["page"]) is not int
        or d["page"] != n
    ):
        raise ValueError("envelope scope mismatch")
    raw = base64.b64decode(d["body"], validate=True)
    if len(raw) > MAX_RESPONSE or hashlib.sha256(raw).hexdigest() != d["sha256"]:
        raise ValueError("body digest mismatch")
    if utc_stamp(d["observed_at"]) != d["observed_at"]:
        raise ValueError("noncanonical timestamp")
    r = extract_archive(raw, cat, n, d["observed_at"])
    if r.record_provider_errors or not r.records or len(r.ready_record_ids) != len(r.records):
        raise ValueError("unresolved extraction")
    return raw, r, hashlib.sha256(data).hexdigest()


def load_page(root, cat, n):
    raw, result, _ = _load_pinned(root, cat, n)
    return raw, result


def _scan_pinned(root, cat):
    archive_url(cat, 1)
    nums = []
    for p in root.iterdir():
        if not safe_file(p.lstat()):
            raise ValueError("unsafe archive entry")
        if p.name in {".lock", "STOP"}:
            continue
        if re.fullmatch(r"[.]page-[0-9]{5}[.]json[.][a-z0-9_]{8}[.]tmp", p.name):
            continue
        if not re.fullmatch(r"page-[0-9]{5}[.]json", p.name):
            raise ValueError("unexpected archive entry")
        nums.append(int(p.name[5:10]))
    if sorted(nums) != list(range(1, len(nums) + 1)) or len(nums) > MAX_PAGES:
        raise ValueError("invalid archive sequence")
    announced = None
    pins = []
    for n in range(1, len(nums) + 1):
        _, r, digest = _load_pinned(root, cat, n)
        pins.append(digest)
        last = r.asset.metadata["last_page"]
        if announced is not None and last != announced:
            raise ValueError("pagination mismatch")
        announced = last
    return len(nums), announced, tuple(pins)


def scan(root, cat):
    saved, announced, _ = _scan_pinned(root, cat)
    return saved, announced


def _import_locked(root, cat, commit, expected=None):
    saved, announced, pins = _scan_pinned(root, cat)
    if expected is not None and (saved, announced, pins) != expected:
        raise ValueError("archive generation changed")
    count = 0
    for n in range(1, saved + 1):
        if (root / "STOP").exists():
            break
        _, result, digest = _load_pinned(root, cat, n)
        if digest != pins[n - 1]:
            raise ValueError("archive envelope changed after scan")
        commit(result)
        count += 1
    return dict(
        category=cat,
        committed=count,
        captured=saved,
        announced=announced,
        complete=announced is not None and count == saved == announced,
        verification="PUBLIC_SNAPSHOT_ONLY",
    )


def import_envelopes(root, cat, commit):
    with locked(root) as root:
        return _import_locked(root, cat, commit)
