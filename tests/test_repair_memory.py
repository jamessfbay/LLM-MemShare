"""Black-box tests for the development repair memory."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "tools/repair_memory.py"
A, B = "a" * 64, "b" * 64
PROPOSAL = {
    "strategy": "scaled_even",
    "lesson": "Check scaled dimensions at 1.5\u00d7.",
    "guardrails": ["Keep unscaled dimensions intact."],
    "candidate_sha256": B,
}
STAGE = {"op": "stage", "receipt": A, "proposal": PROPOSAL}
READ = {"op": "read", "receipt": A}
REVOKE = {"op": "revoke", "receipt": A}
PROPOSED = {"receipt": A, "proposal": PROPOSAL, "status": "proposed",
            "production_authorized": False}
REVOKED = {"receipt": A, "status": "revoked", "production_authorized": False}


def checksum(obj):
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode()).hexdigest()


class RepairMemoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "private"
        self.folder.mkdir(mode=0o700)
        self.state = self.folder / "memshare-repair-v1.json"

    def invoke(self, req, **env):
        proc = subprocess.run(
            [sys.executable, "-I", CLI, self.folder],
            input=req if isinstance(req, bytes) else json.dumps(req).encode(),
            capture_output=True, timeout=10, env={"PATH": os.defpath, **env},
        )
        self.assertEqual(proc.stderr, b"")
        result = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, int("error" in result))
        return result

    def reject(self, req, **env):
        self.assertEqual(self.invoke(req, **env).keys(), {"error"})

    def test_immutable_proposal_and_retry(self):
        self.reject(READ)
        self.reject(REVOKE)
        self.assertEqual(self.invoke(STAGE), PROPOSED)
        info = self.state.stat()
        self.assertEqual(info.st_mode & 0o777, 0o600)
        state = json.loads(self.state.read_bytes())
        self.assertEqual(state.pop("sha256"), checksum(state))
        for req in (STAGE, READ, REVOKE):
            self.reject(dict(req, receipt=B))
        for change in ({"strategy": "always_even"}, {"candidate_sha256": A},
                       {"lesson": "Changed."}, {"guardrails": ["Changed."]}):
            self.reject(dict(STAGE, proposal=dict(PROPOSAL, **change)))
        self.assertEqual(self.invoke(STAGE), PROPOSED)
        self.assertEqual(self.invoke(READ), PROPOSED)
        self.assertEqual(self.state.stat().st_ino, info.st_ino)

    def test_revoke_persists_and_drops_proposal(self):
        self.assertEqual(self.invoke(STAGE), PROPOSED)
        self.assertEqual(self.invoke(REVOKE), REVOKED)
        state = json.loads(self.state.read_bytes())
        self.assertNotIn("proposal", state)
        self.assertEqual(state.pop("sha256"), checksum(state))
        for req in (STAGE, READ, dict(STAGE, receipt=B), dict(REVOKE, receipt=B)):
            self.reject(req)
        self.assertEqual(self.invoke(REVOKE), REVOKED)

    def test_competing_writers_agree_with_read(self):
        other = dict(STAGE, proposal=dict(PROPOSAL, strategy="always_even"))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.invoke, [STAGE, other]))
        winner, = [item for item in results if "error" not in item]
        self.assertEqual(self.invoke(READ), winner)
        self.assertEqual(self.invoke(dict(STAGE, proposal=winner["proposal"])), winner)

    def test_strict_bounded_input(self):
        raw = json.dumps(STAGE).encode()
        for req in (b"\xff", b"[]", raw + b"{}", raw.ljust(4097),
                    raw.replace(b'"lesson":', b'"lesson":"x","lesson":'),
                    dict(READ, op="stage"), dict(STAGE, op="read"),
                    dict(STAGE, op="apply"), dict(STAGE, receipt=A.upper()),
                    dict(STAGE, production_authorized=True), dict(STAGE, source="x")):
            self.reject(req)
        for change in ({"source": "x"}, {"strategy": "unchanged"}, {"lesson": 42},
                       {"lesson": " "}, {"lesson": "x" * 513}, {"lesson": "x\ny"},
                       {"guardrails": []}, {"guardrails": ["x"] * 9},
                       {"guardrails": ["x" * 257]}, {"guardrails": [None]},
                       {"guardrails": "rule"}, {"candidate_sha256": B[:-1]}):
            with self.subTest(change=change):
                self.reject(dict(STAGE, proposal=dict(PROPOSAL, **change)))
        self.assertEqual(list(self.folder.iterdir()), [])
        req = dict(STAGE, proposal=dict(PROPOSAL, strategy="always_even"))
        self.assertEqual(self.invoke(req), dict(PROPOSED, proposal=req["proposal"]))

    def test_storage_and_development_guards(self):
        self.reject(STAGE, NODE_ENV="production")
        self.reject(STAGE, NOX_DEPLOY_LEARNING="1")
        self.folder.chmod(0o755)
        self.reject(STAGE)
        self.folder.chmod(0o700)
        target = self.folder.parent / "target"
        self.state.symlink_to(target)
        self.reject(STAGE)
        self.assertFalse(target.exists())
        self.assertTrue(self.state.is_symlink())
        self.folder.rename(target)
        self.folder.symlink_to(target)
        self.reject(STAGE)

    def test_corruption_and_invalid_checksummed_state_fail_closed(self):
        self.assertEqual(self.invoke(STAGE), PROPOSED)
        state = json.loads(self.state.read_bytes())
        state["proposal"]["lesson"] = "Changed."
        self.state.write_text(json.dumps(state))
        for req in (STAGE, READ, REVOKE):
            self.reject(req)
        del state["sha256"]
        state["proposal"]["source"] = "not allowed"
        self.state.write_text(json.dumps(dict(state, sha256=checksum(state))))
        self.reject(READ)
        self.state.write_bytes(b" " * 32769)
        self.reject(STAGE)


if __name__ == "__main__":
    unittest.main()
