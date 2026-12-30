"""Black-box tests for the isolated, in-memory cross-recall CLI."""

import copy
import itertools
import json
from pathlib import Path
import subprocess
import sys
import unittest


CLI = Path(__file__).resolve().parents[1] / "tools" / "cross_recall.py"


def memory(task="h1", repo="source", bucket="a", hits=(1, 0, 1)):
    return {"id": task, "group": repo, "bucket": bucket,
            "hits": dict(zip(("hybrid", "semantic", "graph"), hits))}


def target(task="t1", repo="destination", bucket="a"):
    return {"id": task, "group": repo, "bucket": bucket}


class CrossRecallTest(unittest.TestCase):
    def invoke(self, request, *args):
        raw = request if isinstance(request, bytes) else json.dumps(request).encode()
        result = subprocess.run([sys.executable, "-I", str(CLI), *args],
                                input=raw, capture_output=True, timeout=5)
        self.assertEqual(result.stderr, b"")
        return result.returncode, json.loads(result.stdout)

    def reject(self, request, *args):
        self.assertEqual(self.invoke(request, *args),
                         (1, {"error": "invalid request"}))

    def test_counts_order_exact_buckets_and_unique_repos(self):
        request = {"history": [memory(), memory("h2", hits=(1, 1, 0)),
                               memory("h3", "other", hits=(0, 1, 1)),
                               memory("h4", "third", "A")],
                   "targets": [target("missing", bucket="absent"), target(),
                               target("again"), target("upper", bucket="A")]}
        code, result = self.invoke(request)
        self.assertEqual(code, 0)
        expected = {"id": "t1", "support": 3, "repos": 2,
                    "hits": {"hybrid": 2, "semantic": 2, "graph": 2},
                    "losses": {"semantic": 1, "graph": 1}}
        self.assertEqual(result, {"recalls": [
            {"id": "missing", "support": 0, "repos": 0,
             "hits": dict.fromkeys(("hybrid", "semantic", "graph"), 0),
             "losses": {"semantic": 0, "graph": 0}},
            expected, dict(expected, id="again"),
            {"id": "upper", "support": 1, "repos": 1,
             "hits": {"hybrid": 1, "semantic": 0, "graph": 1},
             "losses": {"semantic": 1, "graph": 0}}]})

    def test_all_hit_combinations(self):
        for hits in itertools.product((0, 1), repeat=3):
            with self.subTest(hits=hits):
                code, result = self.invoke({"history": [memory(hits=hits)],
                                            "targets": [target()]})
                self.assertEqual(code, 0)
                self.assertEqual(result["recalls"][0]["losses"], {
                    "semantic": int(hits[0] == 1 and hits[1] == 0),
                    "graph": int(hits[0] == 1 and hits[2] == 0)})

    def test_empty_lists(self):
        self.assertEqual(self.invoke({"history": [], "targets": []}),
                         (0, {"recalls": []}))
        self.assertEqual(self.invoke({"history": [], "targets": [target()]})
                         [1]["recalls"][0]["support"], 0)

    def test_global_overlap_even_in_unmatched_buckets(self):
        for row in (target(repo="source", bucket="elsewhere"),
                    target(task="h1", bucket="elsewhere")):
            self.reject({"history": [memory()], "targets": [target(), row]})

    def test_invalid_shapes(self):
        for request in (None, [], {}, {"history": []},
                        {"history": [], "targets": [], "extra": 0},
                        {"history": {}, "targets": []},
                        {"history": [], "targets": None}):
            self.reject(request)
        for side, row in (("history", memory()), ("targets", target())):
            for bad in (None, [], {}, dict(row, extra=0)):
                self.reject({"history": [], "targets": [], side: [bad]})
            for field in row:
                bad = dict(row)
                del bad[field]
                self.reject({"history": [], "targets": [], side: [bad]})
            for field in ("id", "group", "bucket"):
                for value in (None, 1, True, [], {}, "", "  "):
                    self.reject({"history": [], "targets": [],
                                 side: [dict(row, **{field: value})]})

    def test_invalid_hits(self):
        for value in (None, [], {}, {"hybrid": 1, "semantic": 0},
                      dict(memory()["hits"], extra=0)):
            self.reject({"history": [dict(memory(), hits=value)], "targets": []})
        for arm in ("hybrid", "semantic", "graph"):
            for value in (True, False, 1.0, 0.0, -1, 2, "1", None):
                row = copy.deepcopy(memory())
                row["hits"][arm] = value
                self.reject({"history": [row], "targets": []})

    def test_invalid_json_and_arguments(self):
        for raw in (b"", b"{", b"\xff", b"{} {}", b"NaN",
                    b'{"history":[],"history":[],"targets":[]}',
                    b'{"history":[],"targets":[],"extra":Infinity}',
                    b'{"history":[],"targets":[{"id":"x","id":"y",'
                    b'"group":"r","bucket":"a"}]}'):
            self.reject(raw)
        self.reject({"history": [], "targets": []}, "unexpected")


if __name__ == "__main__":
    unittest.main()
