"""Subprocess tests for the offline selection lock."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools/path_lock.py"
FREEZE = {"op": "freeze", "candidate": "hybrid", "calibration_sha256": "a" * 64,
          "panel_sha256": "b" * 64, "components_sha256": "c" * 64}
VERIFY = dict(FREEZE, op="verify")


class PathLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "campaign"
        self.folder.mkdir(mode=0o700)
        self.lock = self.folder / "path-lock.json"

    def run_cli(self, request, **env):
        result = subprocess.run(
            [sys.executable, "-I", "-B", CLI, self.folder],
            input=request if isinstance(request, str) else json.dumps(request),
            env={"PATH": os.defpath, **env}, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.stderr, "")
        output = json.loads(result.stdout)
        self.assertEqual(result.returncode, int("error" in output))
        return output

    def reject(self, request, **env):
        self.assertEqual(self.run_cli(request, **env).keys(), {"error"})

    def test_freeze_retry_and_read_only_verify(self):
        result = self.run_cli(FREEZE)
        data = self.lock.read_bytes()
        self.assertEqual(json.loads(data), {k: v for k, v in FREEZE.items() if k != "op"})
        self.assertEqual(result, {"locked": True, "production_authorized": False,
                                  "lock_sha256": hashlib.sha256(data).hexdigest()})
        self.assertEqual(self.lock.stat().st_mode & 0o777, 0o400)
        self.folder.chmod(0o500)
        self.addCleanup(self.folder.chmod, 0o700)
        before = self.lock.stat(), self.folder.stat()
        self.assertEqual(self.run_cli(dict(reversed(list(FREEZE.items())))), result)
        self.assertEqual(self.run_cli(VERIFY), result)
        self.assertEqual((self.lock.stat(), self.folder.stat()), before)
        self.assertEqual(list(self.folder.iterdir()), [self.lock])

    def test_missing_verify_never_creates(self):
        self.reject(VERIFY)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.folder.rmdir()
        self.reject(FREEZE)
        self.assertFalse(self.folder.exists())

    def test_drift_cannot_change_lock(self):
        result = self.run_cli(FREEZE)
        for key in FREEZE.keys() - {"op"}:
            value = "anchor" if key == "candidate" else "0" * 64
            for request in (FREEZE, VERIFY):
                with self.subTest(key=key, op=request["op"]):
                    self.reject({**request, key: value})
        self.assertEqual(self.run_cli(VERIFY), result)

    def test_concurrent_freezes_have_one_winner(self):
        requests = [dict(FREEZE, candidate=c) for c in ("anchor", "rrf", "structure", "hybrid")]
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(self.run_cli, requests))
        winner, = [i for i, result in enumerate(results) if result.get("locked")]
        self.assertEqual(self.run_cli(dict(requests[winner], op="verify")), results[winner])
        self.assertEqual(list(self.folder.iterdir()), [self.lock])

    def test_invalid_input_and_deployment_rejected_before_freeze(self):
        for change in ({"candidate": "other"}, {"candidate": []}, {"op": "replace"},
                       {"holdout": True}, {"panel_sha256": "A" * 64},
                       {"components_sha256": "b" * 63}, {"calibration_sha256": None}):
            self.reject({**FREEZE, **change})
        self.reject({"op": "freeze"})
        self.reject('{"op":"freeze",' + json.dumps(FREEZE)[1:])
        self.reject(json.dumps(FREEZE) + "{}")
        self.reject(" " * 4096 + json.dumps(FREEZE))
        self.reject(FREEZE, NODE_ENV=" Production ")
        self.reject(FREEZE, NOX_DEPLOY_LEARNING="1")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_unsafe_directory_and_links(self):
        self.folder.chmod(0o755)
        self.reject(FREEZE)
        self.folder.chmod(0o700)
        target = self.folder.parent / "target"
        self.folder.rename(target)
        self.folder.symlink_to(target)
        self.reject(FREEZE)
        self.assertEqual(list(target.iterdir()), [])
        self.folder.unlink()
        target.rename(self.folder)
        self.lock.symlink_to(target)
        self.reject(FREEZE)
        self.reject(VERIFY)
        self.assertTrue(self.lock.is_symlink())
        self.assertFalse(target.exists())

    def test_unsafe_or_corrupt_lock_is_never_repaired(self):
        self.run_cli(FREEZE)
        alias = self.folder / "alias"
        os.link(self.lock, alias)
        self.reject(VERIFY)
        alias.unlink()
        self.lock.chmod(0o644)
        self.reject(FREEZE)
        self.lock.write_bytes(b"{}")
        self.lock.chmod(0o400)
        self.reject(FREEZE)
        self.reject(VERIFY)
        self.assertEqual(self.lock.read_bytes(), b"{}")


if __name__ == "__main__":
    unittest.main()
