"""Black-box tests for the development transfer handoff."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "tools/transfer_handoff.py"
A, B, C = (char * 64 for char in "abc")
READ = {"op": "read", "domain": "finqa", "receipt": A}
FIRST = dict(READ, op="publish", previous=None, active="lexical")
SECOND = dict(FIRST, previous=A, receipt=B, active="coverage")


class TransferTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "private"
        self.folder.mkdir(mode=0o700)
        self.state = self.folder / "memshare-transfer-v2-finqa.json"

    def invoke(self, req, **env):
        proc = subprocess.run(
            [sys.executable, "-I", CLI, self.folder],
            input=req if isinstance(req, str) else json.dumps(req),
            text=True, capture_output=True, timeout=10, env={"PATH": os.defpath, **env},
        )
        self.assertEqual(proc.stderr, "")
        out = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, int("error" in out))
        return out

    def reject(self, req, **env):
        self.assertEqual(self.invoke(req, **env).keys(), {"error"})

    def test_publish_read_retry_and_replay(self):
        self.reject(READ)
        self.reject(SECOND)
        for req in (FIRST, SECOND):
            expected = {key: req[key] for key in ("domain", "active", "receipt")}
            self.assertEqual(self.invoke(req), expected)
            inode = self.state.stat().st_ino
            self.assertEqual(self.invoke(req), expected)
            self.assertEqual(self.state.stat().st_ino, inode)
            self.assertEqual(self.invoke(dict(READ, receipt=req["receipt"])), expected)
        self.reject(dict(SECOND, active="structure"))
        self.reject(dict(SECOND, previous=None))
        self.reject(dict(SECOND, receipt=C))
        self.reject(FIRST)
        self.reject(dict(FIRST, previous=B))
        self.reject(READ)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        state = json.loads(self.state.read_bytes())
        digest = state.pop("sha256")
        data = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        self.assertEqual(digest, hashlib.sha256(data.encode()).hexdigest())
        self.assertEqual(state["version"], 2)
        self.assertEqual(state["receipts"], [A, B])

    def test_revocation_survives_retries_and_is_domain_local(self):
        self.invoke(FIRST)
        self.invoke(SECOND)
        self.reject(dict(READ, domain="swe", receipt=B))
        swe = dict(FIRST, domain="swe", receipt=B, active="baseline")
        self.assertEqual(self.invoke(swe)["active"], "baseline")
        self.reject(dict(READ, op="revoke"))
        read = dict(READ, receipt=B)
        for _ in range(2):
            self.assertEqual(self.invoke(dict(read, op="revoke")),
                             {"domain": "finqa", "receipt": B, "revoked": True})
        for req in (read, FIRST, SECOND, dict(SECOND, receipt=C, previous=B)):
            self.reject(req)
        self.assertEqual(self.invoke(dict(read, domain="swe"))["active"], "baseline")
        self.assertEqual(self.invoke(dict(SECOND, receipt=C, previous=B, domain="swe",
                                          active="hybrid"))["active"], "hybrid")

    def test_concurrent_writers_have_one_winner(self):
        self.invoke(FIRST)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.invoke, [SECOND, dict(SECOND, receipt=C, active="structure")]))
        winner, = [item for item in results if "receipt" in item]
        self.assertEqual(self.invoke(dict(READ, receipt=winner["receipt"])), winner)

    def test_strict_requests_and_dev_only(self):
        for change in ({"domain": "other"}, {"receipt": A.upper()}, {"receipt": A[:-1]},
                       {"previous": []}, {"active": "unknown"}, {"hits": {}},
                       {"id": "example", "group": "group"}, {"op": "reset"}):
            with self.subTest(change=change):
                self.reject(dict(FIRST, **change))
        self.reject({key: value for key, value in FIRST.items() if key != "previous"})
        self.reject('{"previous":null,' + json.dumps(FIRST)[1:])
        self.reject(json.dumps(FIRST) + "{}")
        self.reject(FIRST, NODE_ENV="production")
        self.reject(FIRST, NOX_DEPLOY_LEARNING="1")
        self.folder.chmod(0o755)
        self.reject(FIRST)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_corrupt_and_misplaced_state_fail_closed(self):
        self.invoke(FIRST)
        swe = self.folder / "memshare-transfer-v2-swe.json"
        swe.write_bytes(self.state.read_bytes())
        swe.chmod(0o600)
        self.reject(dict(READ, domain="swe"))
        state = json.loads(self.state.read_bytes())
        self.state.write_text(json.dumps(dict(state, active="structure")))
        self.reject(READ)
        self.reject(SECOND)

    def test_no_symlink_following(self):
        outside = self.folder.parent / "outside"
        self.state.symlink_to(outside)
        self.reject(FIRST)
        self.assertTrue(self.state.is_symlink())
        self.assertFalse(outside.exists())
        self.folder.rename(outside)
        self.folder.symlink_to(outside)
        self.reject(dict(FIRST, domain="swe"))
        self.assertEqual(len(list(outside.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
