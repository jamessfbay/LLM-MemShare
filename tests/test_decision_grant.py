"""Focused tests for pure, fail-closed decision grant evaluation."""

from copy import deepcopy
import unittest

from tools.decision_grant import allowed


TARGET = {"case": "case-1", "scope": "review", "receipt": "a" * 64,
          "recipient": "reviewer"}
GRANT = {**TARGET, "expires_at": 101, "revoked": False}


class DecisionGrantTest(unittest.TestCase):
    def check(self, expected, grants, **changes):
        self.assertIs(allowed(grants, **{**TARGET, "now": 100, **changes}), expected)

    def test_valid_empty_and_expiry_boundary(self):
        self.check(True, [dict(GRANT)])
        self.check(False, [])
        for expiry in (99, 100, 101):
            with self.subTest(expiry=expiry):
                self.check(expiry > 100, [{**GRANT, "expires_at": expiry}])
        self.check(True, [{**GRANT, "expires_at": 0}], now=-1)
        self.check(True, [{**GRANT, "expires_at": 10**30}], now=10**30 - 1)

    def test_each_target_field_must_match_exactly(self):
        for key, value in TARGET.items():
            other = "b" * 64 if key == "receipt" else value.upper()
            with self.subTest(key=key):
                grant = {**GRANT, key: other}
                self.check(False, [grant])
                self.check(True, [grant, dict(GRANT)])
                self.check(True, [dict(GRANT), {**grant, "revoked": True}])

    def test_revocation_overrides_in_both_orders_even_when_expired(self):
        for expiry in (-1, 100, 101):
            revoked = {**GRANT, "revoked": True, "expires_at": expiry}
            with self.subTest(expiry=expiry):
                self.check(False, [revoked])
                self.check(False, [dict(GRANT), revoked])
                self.check(False, [revoked, dict(GRANT)])

    def test_expired_grant_does_not_override_live_grant(self):
        expired = {**GRANT, "expires_at": 99}
        self.check(True, [expired, dict(GRANT)])
        self.check(True, [dict(GRANT), expired])

    def test_malformed_containers_and_keys(self):
        for grants in (None, {}, (), (GRANT,), "grants", iter([GRANT]), True):
            self.check(False, grants)
        malformed = [None, [], (), "grant", 1, {**GRANT, "extra": True},
                     {**GRANT, 1: True}]
        malformed.extend({k: v for k, v in GRANT.items() if k != missing}
                         for missing in GRANT)
        for grant in malformed:
            with self.subTest(grant=grant):
                self.check(False, [grant, dict(GRANT)])
                self.check(False, [dict(GRANT), grant])

    def test_invalid_request_and_grant_field_types(self):
        invalid = {
            "case": ("", None, 1, True, [], {}),
            "scope": ("", None, 1, True, [], {}),
            "recipient": ("", None, 1, True, [], {}),
            "receipt": (None, 1, True, [], {}, "", "a" * 63, "a" * 65,
                        "A" * 64, "g" * 64, "a" * 63 + "\n", "０" * 64),
            "expires_at": (None, True, False, 101.0, "101", [], {}),
            "revoked": (None, 0, 1, "false", [], {}),
        }
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    bad = {**GRANT, key: value}
                    self.check(False, [dict(GRANT), bad])
                    self.check(False, [bad, dict(GRANT)])
                    if key in TARGET:
                        self.check(False, [dict(GRANT)], **{key: value})
                    elif key == "expires_at":
                        self.check(False, [dict(GRANT)], now=value)

    def test_malformed_unrelated_grant_still_denies(self):
        self.check(False, [dict(GRANT), {**GRANT, "case": "other", "revoked": 0}])

    def test_no_mutation_or_cached_decision(self):
        grants = [dict(GRANT)]
        before = deepcopy(grants)
        self.check(True, grants)
        self.assertEqual(grants, before)
        self.check(False, grants, now=101)
        self.check(True, grants)
        grants[0]["revoked"] = True
        revoked = deepcopy(grants)
        self.check(False, grants)
        self.assertEqual(grants, revoked)
        grants[0]["revoked"] = False
        self.check(True, grants)
        grants.clear()
        self.check(False, grants)


if __name__ == "__main__":
    unittest.main()
