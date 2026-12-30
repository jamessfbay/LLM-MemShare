"""Offline contract tests for the development sharing filter."""

import copy
import unittest

from tools.repair_access import share


def row(case="a", **changes):
    result = dict(case=case, repo="owner/repo", language="go", outcome="first",
                  evidence="a" * 64, scope="package", failure_tags=[])
    result.update(changes)
    return result


def grant(case="a", **changes):
    result = dict(case=case, evidence="a" * 64, recipient="reader",
                  expires_at=100, revoked=False)
    result.update(changes)
    return result


class ShareTests(unittest.TestCase):
    def test_default_deny_and_exact_recipient(self):
        self.assertEqual(share([row()], [], "reader", 1), [])
        self.assertEqual(share([row()], [grant()], "other", 1), [])
        self.assertEqual(share([row()], [grant("other")], "reader", 1), [])

    def test_evidence_tamper_denied(self):
        self.assertEqual(share([row(evidence="b" * 64)], [grant()], "reader", 1), [])
        self.assertEqual(share([row()], [grant(evidence="b" * 64)], "reader", 1), [])

    def test_expiration_exclusive_and_rechecked(self):
        rows, grants = [row()], [grant()]
        self.assertEqual(share(rows, grants, "reader", 99), rows)
        self.assertEqual(share(rows, grants, "reader", 100), [])
        self.assertEqual(share(rows, grants, "reader", 101), [])
        grants[0]["revoked"] = True
        self.assertEqual(share(rows, grants, "reader", 99), [])

    def test_revocation_wins_in_both_orders_even_if_expired(self):
        grants = [grant(), grant(revoked=True, expires_at=0)]
        for ordered in (grants, grants[::-1]):
            self.assertEqual(share([row()], ordered, "reader", 1), [])

    def test_revocation_is_specific_to_recipient_case_and_evidence(self):
        grants = [grant(), grant(recipient="other", revoked=True),
                  grant("other", revoked=True), grant(evidence="b" * 64, revoked=True)]
        self.assertEqual(share([row()], grants, "reader", 1), [row()])

    def test_scope_preserved_without_repository_wide_authorization(self):
        rows = [row("c", scope="repository"), row("b", scope="subset"), row("a")]
        grants = [grant("c"), grant("b"), grant("a")]
        before = copy.deepcopy((rows, grants))
        result = share(rows, grants, "reader", 1)
        self.assertEqual([r["case"] for r in result], ["a", "b", "c"])
        for actual, original in zip(result, reversed(rows)):
            self.assertIs(actual, original)
        self.assertEqual((rows, grants), before)
        self.assertEqual(share(rows, [grant("c")], "reader", 1), [rows[0]])

    def test_outcomes(self):
        for outcome in ("first", "model_retry", "assisted_retry", "failed", "unverified"):
            with self.subTest(outcome=outcome):
                rows = [row(outcome=outcome, language="rust")]
                expected = [] if outcome == "unverified" else rows
                self.assertEqual(share(rows, [grant(), grant()], "reader", 1), expected)

    def test_duplicate_cases_rejected_even_without_grants(self):
        with self.assertRaises(ValueError):
            share([row(), row(evidence="b" * 64)], [], "reader", 1)

    def test_malformed_rows_fail_closed(self):
        bad_rows = [row(outcome="unknown"), row(outcome=[]), row(case=""),
                    row(evidence="A" * 64), row(scope="all"), row(language="python"),
                    row(repo="repo"), row(failure_tags=["bad", "bad"]),
                    row(failure_tags=[[]]), row(failure_tags=["Bad"]),
                    row(extra=True), {}]
        for bad in bad_rows:
            with self.subTest(row=bad), self.assertRaises(ValueError):
                share([row("valid"), bad], [grant("valid")], "reader", 1)

    def test_malformed_grants_fail_closed_even_for_other_recipient(self):
        bad_grants = [grant(expires_at=True), grant(expires_at=1.5), grant(revoked=1),
                      grant(evidence="a" * 63), grant(case=""), grant(recipient=""),
                      grant(extra=True), {}]
        for bad in bad_grants:
            with self.subTest(grant=bad), self.assertRaises(ValueError):
                share([row()], [grant(), bad], "reader", 1)
        with self.assertRaises(ValueError):
            share([row()], [grant(), grant(recipient="other", revoked="false")], "reader", 1)

    def test_invalid_call_arguments(self):
        for args in ((None, [], "reader", 1), ([], None, "reader", 1),
                     ([], [], "", 1), ([], [], [], 1), ([], [], "reader", True),
                     ([], [], "reader", 1.5)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                share(*args)


if __name__ == "__main__":
    unittest.main()
