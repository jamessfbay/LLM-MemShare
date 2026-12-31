"""Offline lineage checks and integration with the decision grant contract."""

from copy import deepcopy
import unittest

from tools.strategy_grants import authorize, authorize_review


class LineageTest(unittest.TestCase):
    def test_diamond_checks_each_reachable_node_once(self):
        parents = {"root": ["a", "b"], "a": ["base"], "b": ["base"],
                   "base": [], "other": []}
        seen = []

        def check(node):
            seen.append(node)
            return node != "other"

        self.assertIs(authorize("root", parents, check), True)
        self.assertCountEqual(seen, ["root", "a", "b", "base"])
        for denied in seen:
            with self.subTest(denied=denied):
                self.assertIs(authorize("root", parents, lambda n: n != denied), False)

    def test_unknowns_cycles_and_invalid_graphs_deny_before_lookup(self):
        graphs = [
            None, [], {}, {"root": ["missing"]}, {"root": ["root"]},
            {"root": ["a"], "a": ["b"], "b": ["a"]},
            {"root": None}, {"root": "a", "a": []}, {"root": ()},
            {"root": [" "]}, {"root": [[]]}, {"root": [1], 1: []},
        ]
        seen = []
        for parents in graphs:
            with self.subTest(parents=parents):
                self.assertIs(authorize("root", parents, seen.append), False)
        for root in (None, "", " ", [], 1):
            self.assertIs(authorize(root, {"root": []}, seen.append), False)
        self.assertEqual(seen, [])

    def test_only_explicit_true_passes_and_lookup_errors_deny(self):
        parents = {"root": ["base"], "base": []}
        self.assertIs(authorize("root", parents, None), False)
        for result in (False, None, 1, "yes", [True]):
            with self.subTest(result=result):
                grants = {"root": True, "base": result}
                self.assertIs(authorize("root", parents, grants.get), False)
        self.assertIs(authorize("root", parents, {"root": True}.__getitem__), False)

    def test_long_lineage_does_not_require_recursion(self):
        parents = {str(i): [str(i + 1)] for i in range(2000)}
        parents["2000"] = []
        self.assertIs(authorize("0", parents, lambda _: True), True)
        parents["2000"] = ["1"]
        self.assertIs(authorize("0", parents, lambda _: True), False)


class OfflineReviewTest(unittest.TestCase):
    def setUp(self):
        self.parents = {"derived": ["parent"], "parent": ["base"], "base": []}
        self.receipts = {"derived": "d" * 64, "parent": "c" * 64, "base": "b" * 64}
        self.grants = [
            dict(case=node, scope="review", receipt=receipt, recipient="reader",
                 expires_at=200, revoked=False)
            for node, receipt in self.receipts.items()
        ]

    def review(self, now=100):
        return authorize_review("derived", self.parents, self.receipts,
                                self.grants, "reader", now)

    def test_transitive_expiry_and_revocation_rechecked_without_mutation(self):
        self.grants[-1]["expires_at"] = 101
        inputs = self.parents, self.receipts, self.grants
        before = deepcopy(inputs)
        self.assertIs(self.review(), True)
        self.assertIs(self.review(now=101), False)
        self.assertEqual(inputs, before)
        self.grants.append(dict(self.grants[-1], expires_at=0, revoked=True))
        self.assertIs(self.review(), False)
        self.grants.reverse()
        self.assertIs(self.review(), False)

    def test_each_ancestor_needs_a_matching_review_grant(self):
        base = self.grants.pop()
        self.assertIs(self.review(), False)
        for key, value in (("case", "other"), ("scope", "deploy"),
                           ("receipt", "a" * 64), ("recipient", "other")):
            with self.subTest(key=key):
                self.grants.append({**base, key: value})
                self.assertIs(self.review(), False)
                self.grants.pop()

    def test_missing_receipt_malformed_grants_and_cycles_deny(self):
        self.grants.append({"case": "unrelated"})
        self.assertIs(self.review(), False)
        self.grants.pop()
        self.parents["base"].append("derived")
        self.assertIs(self.review(), False)
        self.parents["base"].clear()
        del self.receipts["base"]
        self.assertIs(self.review(), False)
        self.receipts = None
        self.assertIs(self.review(), False)


if __name__ == "__main__":
    unittest.main()
