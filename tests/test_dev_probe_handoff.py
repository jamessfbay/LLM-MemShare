"""Exercise the isolated CLI with disposable campaign directories."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "tools/dev_probe_handoff.py"
POLICY = dict.fromkeys(("available_total", "none", "single", "pair", "dense_context", "dense"),
                       "adaptive")
A, B, C = (c * 64 for c in "abc")


class HandoffTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "dev-1"
        self.folder.mkdir(mode=0o700)
        self.state = self.folder / "memshare-dev-probe.json"
        self.base = {"campaign": "dev-1", "receipt": A}
        self.first = dict(self.base, operation="publish", previous=None, policy=POLICY)

    def run_cli(self, request, **env):
        result = subprocess.run(
            [sys.executable, "-I", CLI, self.folder],
            input=request if isinstance(request, str) else json.dumps(request),
            text=True, capture_output=True, timeout=10,
            env={"PATH": os.defpath, **env},
        )
        self.assertEqual(result.stderr, "")
        output = json.loads(result.stdout)
        self.assertEqual(result.returncode, int("error" in output))
        return output

    def reject(self, request, **env):
        self.assertEqual(self.run_cli(request, **env).keys(), {"error"})

    def test_versions_retries_and_receipt_reuse(self):
        read = dict(self.base, operation="read")
        self.reject(read)
        self.reject(dict(self.first, previous=B))
        self.assertEqual(self.run_cli(self.first), {"receipt": A, "policy": POLICY})
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        updated = dict(POLICY, dense="lead")
        self.reject(dict(self.first, policy=updated))
        second = dict(self.first, previous=A, receipt=B, policy=updated)
        expected = {"receipt": B, "policy": updated}
        self.assertEqual(self.run_cli(second), expected)
        snapshot = self.state.stat()
        self.assertEqual(json.loads(self.state.read_text())["version"], 2)
        self.assertEqual(self.run_cli(second), expected)
        self.reject(dict(second, previous=None))
        self.reject(dict(self.first, previous=B))
        self.reject(self.first)
        self.reject(read)
        self.assertEqual(self.run_cli(dict(read, receipt=B)), expected)
        self.assertEqual(snapshot.st_ino, self.state.stat().st_ino)

    def test_revocation_is_sticky(self):
        self.run_cli(self.first)
        revoke = dict(self.base, operation="revoke")
        self.reject(dict(revoke, receipt=B))
        for _ in range(2):
            self.assertEqual(self.run_cli(revoke), {"receipt": A, "revoked": True})
        self.reject(dict(self.base, operation="read"))
        self.reject(self.first)
        self.reject(dict(self.first, previous=A, receipt=B))

    def test_single_winner(self):
        self.assertIn("policy", self.run_cli(self.first))
        with ThreadPoolExecutor(2) as pool:
            results = pool.map(self.run_cli, [dict(self.first, previous=A, receipt=r)
                                              for r in (B, C)])
            winner, = [item for item in results if "receipt" in item]
        read = dict(self.base, receipt=winner["receipt"], operation="read")
        self.assertEqual(self.run_cli(read), winner)

    def test_rejects_malformed_or_out_of_scope_requests(self):
        for change in ({"labels": []}, {"campaign": "other"}, {"receipt": A.upper()},
                       {"receipt": "abcd"}, {"policy": {}}, {"policy": dict(POLICY, gold=[])},
                       {"policy": dict(POLICY, none="unknown")}, {"operation": "reset"}):
            with self.subTest(change=change):
                self.reject(dict(self.first, **change))
        self.reject(json.dumps(self.first) + "{}")
        self.reject('{"previous":null,' + json.dumps(self.first)[1:])
        self.reject(self.first, NODE_ENV="production")
        self.reject(self.first, NOX_DEPLOY_LEARNING="1")
        self.folder.chmod(0o755)
        self.reject(self.first)
        self.assertFalse(self.state.exists())

    def test_integrity_and_scope_fail_closed(self):
        self.run_cli(self.first)
        original = json.loads(self.state.read_text())
        for change in ({"policy": dict(POLICY, dense="keep")}, {"schema": "other"}, {"version": 2},
                       {"campaign": "dev-2"}):
            state = {**original, **change}
            if "policy" not in change:
                del state["sha256"]
                data = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
                state["sha256"] = hashlib.sha256(data).hexdigest()
            self.state.write_text(json.dumps(state))
            self.reject(dict(self.base, operation="read"))
            self.reject(self.first)

    def test_no_follow(self):
        target = self.folder.parent / "outside"
        self.state.symlink_to(target)
        self.reject(self.first)
        self.assertTrue(self.state.is_symlink())
        self.assertFalse(target.exists())
        self.folder.rename(target)
        (target / self.state.name).unlink()
        self.folder.symlink_to(target)
        self.reject(self.first)
        self.assertEqual(list(target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
