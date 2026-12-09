import base64
import hashlib
import json
import os
import stat
import fcntl
import re
from pathlib import Path
from contextlib import contextmanager
from .adapter import extract_page
from .sibur_parser import MAX_RESPONSE, page_url
from arvectum_data.acquisition import AcquisitionRequest, RenderMode, AcquisitionError
from arvectum_data.connectors.http import PublicHTTPTransport
from arvectum_data.connectors.policy import ConnectorExecutor
from arvectum_data.connectors.models import ConnectorPolicy
from arvectum_data.storage.atomic_json import write_atomic_json


def safe_file(s):
    return (
        stat.S_ISREG(s.st_mode)
        and s.st_nlink == 1
        and s.st_uid == os.getuid()
        and not s.st_mode & 0o077
    )


@contextmanager
def locked(root):
    root = Path(root)
    s = root.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("private directory required")
    fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not safe_file(os.fstat(fd)):
            raise ValueError("unsafe lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root
    finally:
        os.close(fd)


def saved_pages(root):
    nums = []
    for p in root.iterdir():
        if not safe_file(p.lstat()):
            raise ValueError("unsafe archive entry")
        if p.name == ".lock":
            continue
        if re.fullmatch(r"[.]page-[0-9]{3}[.]json[.][a-z0-9_]{8}[.]tmp", p.name):
            continue
        if not re.fullmatch(r"page-[0-9]{3}[.]json", p.name):
            raise ValueError("unexpected archive entry")
        nums.append(int(p.name[5:8]))
    if sorted(nums) != list(range(1, len(nums) + 1)) or len(nums) > 40:
        raise ValueError("invalid archive sequence")
    return len(nums)


def read_page(root, n):
    p = root / f"page-{n:03d}.json"
    if not safe_file(p.lstat()) or p.stat().st_size > MAX_RESPONSE * 2:
        raise ValueError("unsafe page")
    d = json.loads(p.read_text())
    if set(d) != {"page", "sha256", "body"} or type(d["page"]) is not int or d["page"] != n:
        raise ValueError("invalid envelope")
    body = base64.b64decode(d["body"], validate=True)
    if len(body) > MAX_RESPONSE or hashlib.sha256(body).hexdigest() != d["sha256"]:
        raise ValueError("digest mismatch")
    return body


def collect(root, transport=None, limit=40, executor=None):
    if type(limit) is not int or not 1 <= limit <= 40:
        raise ValueError("invalid limit")
    transport = transport if transport is not None else PublicHTTPTransport(max_redirects=0)
    executor = (
        executor
        if executor is not None
        else ConnectorExecutor(
            ConnectorPolicy(max_attempts=2, base_delay_s=2, max_delay_s=2, min_interval_s=0.7)
        )
    )

    def fetch(n):
        url = page_url(n)
        req = AcquisitionRequest(
            url=url,
            timeout_s=8,
            max_bytes=MAX_RESPONSE,
            render_mode=RenderMode.NEVER,
            headers={"X-Requested-With": "XMLHttpRequest", "User-Agent": "Mozilla/5.0"},
        )
        s = executor.run(lambda: transport.fetch(req))
        if s.requested_url != url or s.final_url != url or s.status_code != 200 or s.rendered:
            raise ValueError("scope mismatch")
        return s.body

    def validated(body, n):
        r = extract_page(body, n)
        if r.record_provider_errors or len(r.ready_record_ids) != len(r.records):
            raise ValueError("unresolved extraction")
        return r.asset.metadata["last_page"]

    with locked(root) as root:
        saved = saved_pages(root)
        if saved > limit:
            raise ValueError("archive exceeds limit")
        announced = None
        for n in range(1, saved + 1):
            last = validated(read_page(root, n), n)
            if announced is not None and last != announced:
                raise ValueError("archive pagination mismatch")
            announced = last

        def receipt(reason):
            return {
                "pages": saved,
                "announced": announced,
                "traversed": announced is not None and saved == announced,
                "reason": reason,
                "verification": "PUBLIC_SNAPSHOT_ONLY",
            }

        if announced is not None and saved == announced:
            return receipt("archived_traversal")
        try:
            for n in range(1, saved + 1):
                if fetch(n) != read_page(root, n):
                    return receipt("prefix_changed")
            for n in range(saved + 1, limit + 1):
                if announced is not None and n > announced:
                    break
                body = fetch(n)
                last = validated(body, n)
                if announced is not None and last != announced:
                    return receipt("pagination_changed")
                p = root / f"page-{n:03d}.json"
                if p.exists():
                    raise ValueError("page exists")
                write_atomic_json(
                    p,
                    {
                        "page": n,
                        "sha256": hashlib.sha256(body).hexdigest(),
                        "body": base64.b64encode(body).decode("ascii"),
                    },
                )
                announced = last
                saved = n
        except (ValueError, OSError, AcquisitionError) as e:
            return receipt(type(e).__name__)
        return receipt("advertised_pages_traversed" if saved == announced else "bounded_partial")
