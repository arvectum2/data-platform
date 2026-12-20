"""Offline regression tests of the canonical Data Platform restore guard.

The database adapter and tiny dump are fictional. No Docker daemon, server,
database connection, snapshot, or production data is used by these tests.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESTORE = ROOT / "scripts" / "ops" / "restore-postgres.sh"
DUMP = b"data-platform PG19 disposable restore fixture\n"
DOCKER = r"""
import json,os,sys
args=sys.argv[1:]
with open(os.environ["FIXTURE_LOG"],"a",encoding="utf-8") as f:
    f.write(json.dumps(args)+"\n")
if args[:2]==["inspect","fixture_container"]:
    print("POSTGRES_USER=fixture_owner")
    print("POSTGRES_DB=fixture_catalog")
    raise SystemExit(0)
assert args[0]=="exec"
tail=args[1:]
if tail[0]=="-i":
    tail=tail[1:]
assert tail[0]=="fixture_container"
tool=tail[1]
if tool=="psql":
    if "FROM pg_database" in tail[-1]:
        if os.environ["FIXTURE_EXISTENCE_MODE"] == "error":
            raise SystemExit(7)
        if os.environ["FIXTURE_EXISTENCE_MODE"] == "unexpected":
            print("fixture probe unavailable")
        elif os.environ["FIXTURE_EXISTS"]=="yes":
            print("1")
    elif "pg_terminate_backend" in tail[-1]:
        assert "fixture_target" in tail[-1]
    elif "count(*) FROM dp_" in tail[-1]:
        if os.environ["FIXTURE_COUNTS_FAIL"] == "yes":
            raise SystemExit(6)
        counts = os.environ["FIXTURE_COUNTS"]
        if counts:
            print(counts)
    else:
        raise SystemExit(90)
elif tool=="createdb":
    assert tail[-1]=="fixture_target"
elif tool=="pg_restore":
    assert tail[tail.index("-d")+1]=="fixture_target"
    assert "--exit-on-error" in tail
    assert sys.stdin.buffer.read()==b"data-platform PG19 disposable restore fixture\n"
    raise SystemExit(5 if os.environ["FIXTURE_RESTORE_FAIL"]=="yes" else 0)
elif tool=="dropdb":
    assert tail[-1]=="fixture_target"
else:
    raise SystemExit(91)
"""


class RestoreGuards(unittest.TestCase):
    def setUp(self) -> None:
        area = tempfile.TemporaryDirectory(prefix="dp-restore-test-")
        self.addCleanup(area.cleanup)
        self.tmp = Path(area.name)
        self.log = self.tmp / "calls.jsonl"
        self.dump = self.tmp / "synthetic.dump"
        self.dump.write_bytes(DUMP)
        self.sidecar = self.dump.with_suffix(".dump.sha256")
        self.sidecar.write_text(hashlib.sha256(DUMP).hexdigest() + "\n", encoding="ascii")
        self.manifest = self.dump.with_suffix(".dump.manifest.json")
        self.manifest.write_text('{"database":"fixture_source"}\n', encoding="ascii")
        self.docker = self.tmp / "docker"
        self.docker.write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -B {shlex.quote(str(self.tmp / 'docker_stub.py'))} \"$@\"\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        (self.tmp / "docker_stub.py").write_text(DOCKER, encoding="utf-8")
        jq = self.tmp / "jq"
        jq.write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -B {shlex.quote(str(self.tmp / 'jq_stub.py'))} \"$@\"\n",
            encoding="utf-8",
        )
        jq.chmod(0o700)
        (self.tmp / "jq_stub.py").write_text(
            "import json,sys\n"
            "assert sys.argv[1:3]==['-r','.database // empty']\n"
            "with open(sys.argv[3],encoding='ascii') as f: print(json.load(f).get('database',''))\n",
            encoding="utf-8",
        )
        shasum = self.tmp / "shasum"
        shasum.write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -B {shlex.quote(str(self.tmp / 'sha_stub.py'))} \"$@\"\n",
            encoding="utf-8",
        )
        shasum.chmod(0o700)
        (self.tmp / "sha_stub.py").write_text(
            "import hashlib,sys\n"
            "assert sys.argv[1:3]==['-a','256']\n"
            "with open(sys.argv[3],'rb') as f: print(hashlib.sha256(f.read()).hexdigest(),sys.argv[3])\n",
            encoding="utf-8",
        )

    def run_restore(
        self,
        target: str = "fixture_target",
        *,
        exists: bool = False,
        bad_restore: bool = False,
        counts: str = "2,3,4,5,6,7",
        bad_counts: bool = False,
        existence_mode: str = "ok",
        replace_confirmed: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.tmp}{os.pathsep}{os.defpath}",
            "HOME": str(self.tmp),
            "LC_ALL": "C",
            "DOCKER_BIN": str(self.docker),
            "FIXTURE_LOG": str(self.log),
            "FIXTURE_EXISTS": "yes" if exists else "no",
            "FIXTURE_RESTORE_FAIL": "yes" if bad_restore else "no",
            "FIXTURE_COUNTS": counts,
            "FIXTURE_COUNTS_FAIL": "yes" if bad_counts else "no",
            "FIXTURE_EXISTENCE_MODE": existence_mode,
        }
        return subprocess.run(
            [
                "/bin/bash",
                str(RESTORE),
                "--container",
                "fixture_container",
                "--backup",
                str(self.dump),
                "--target-db",
                target,
                *(["--replace"] if replace_confirmed else []),
            ],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def docker_calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def tools(self) -> list[str]:
        return [a[3] if a[1] == "-i" else a[2] for a in self.docker_calls() if a[0] == "exec"]

    def test_production_target_is_rejected_before_docker(self) -> None:
        result = self.run_restore("arvectum_data")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("refusing to restore over production database", result.stderr)
        self.assertEqual(self.docker_calls(), [])

    def test_wrong_checksum_never_reaches_database(self) -> None:
        self.sidecar.write_text("0" * 64 + "\n", encoding="ascii")
        result = self.run_restore()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("backup checksum mismatch", result.stderr)
        self.assertEqual(self.tools(), [])

    def test_source_target_is_rejected_even_when_checksum_matches(self) -> None:
        result = self.run_restore("fixture_source")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("refusing to restore over source database", result.stderr)
        self.assertEqual(self.tools(), [])

    def test_existing_target_without_replace_is_preserved(self) -> None:
        result = self.run_restore(exists=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("target database already exists", result.stderr)
        self.assertEqual(self.tools(), ["psql"])

    def test_restore_error_drops_only_disposable_target_and_has_no_success_receipt(self) -> None:
        result = self.run_restore(bad_restore=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("restore failed", result.stderr)
        self.assertEqual(self.tools(), ["psql", "createdb", "pg_restore", "dropdb"])
        self.assertEqual(self.docker_calls()[-1][-1], "fixture_target")
        self.assertNotIn("RESTORED_DB=", result.stdout)
        self.assertNotIn("COUNTS=", result.stdout)

    def test_verified_new_target_produces_receipt_without_cleanup(self) -> None:
        result = self.run_restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tools(), ["psql", "createdb", "pg_restore", "psql"])
        self.assertIn("RESTORED_DB=fixture_target", result.stdout)
        self.assertIn(f"SHA256={hashlib.sha256(DUMP).hexdigest()}", result.stdout)
        self.assertIn("COUNTS=2,3,4,5,6,7", result.stdout)


    def test_unverified_counts_never_emit_success_or_remove_target(self) -> None:
        for counts in (
            "",
            "1,2,3,4,5",
            "1,2,3,4,5,6,7",
            "1,2,3,4,5,-6",
            "1,2,3,4,5,oops",
            "1,2,3,4,5,6\n7,8,9,10,11,12",
            "1,2,3,4,5, 6",
            "1,2,3,4,5,06",
        ):
            with self.subTest(counts=counts):
                first = len(self.tools())
                result = self.run_restore(counts=counts)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("expected six nonnegative counts", result.stderr)
                self.assertEqual(self.tools()[first:], ["psql", "createdb", "pg_restore", "psql"])
                for receipt in ("RESTORED_DB=", "SHA256=", "COUNTS="):
                    self.assertNotIn(receipt, result.stdout)

    def test_count_query_error_never_emits_success_or_removes_target(self) -> None:
        result = self.run_restore(bad_counts=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("could not read six validation counts", result.stderr)
        self.assertEqual(self.tools(), ["psql", "createdb", "pg_restore", "psql"])
        for receipt in ("RESTORED_DB=", "SHA256=", "COUNTS="):
            self.assertNotIn(receipt, result.stdout)

    def test_all_zero_counts_are_a_valid_receipt(self) -> None:
        result = self.run_restore(counts="0,0,0,0,0,0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("COUNTS=0,0,0,0,0,0", result.stdout)


    def test_failed_existence_probe_must_stop_before_any_target_mutation(self) -> None:
        result = self.run_restore(existence_mode="error")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("could not verify target database existence", result.stderr)
        self.assertEqual(self.tools(), ["psql"])
        self.assertNotIn("RESTORED_DB=", result.stdout)

    def test_unexpected_existence_probe_result_must_stop_before_mutation(self) -> None:
        result = self.run_restore(existence_mode="unexpected")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("unexpected target database existence result", result.stderr)
        self.assertEqual(self.tools(), ["psql"])
        self.assertNotIn("RESTORED_DB=", result.stdout)

    def test_successful_explicit_replace_preserves_existing_procedure(self) -> None:
        result = self.run_restore(exists=True, replace_confirmed=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tools(), ["psql", "psql", "dropdb", "createdb", "pg_restore", "psql"])
        self.assertIn("RESTORED_DB=fixture_target", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
