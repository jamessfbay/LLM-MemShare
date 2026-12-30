"""Offline development filter only; this module does not authenticate recipients."""

import re


_ROW_KEYS = {
    "case", "repo", "language", "outcome", "evidence", "scope", "failure_tags"
}
_GRANT_KEYS = {"case", "evidence", "recipient", "expires_at", "revoked"}
_OUTCOMES = {"first", "model_retry", "assisted_retry", "failed", "unverified"}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def share(rows, grants, recipient, now):
    """Return authorized original rows sorted by case ID, excluding unverified.

    Inputs must be lists of exact-schema dictionaries. Malformed input or
    duplicate case IDs raises ValueError before any rows are returned. ``now``
    and expiration values are integer Unix seconds (not booleans). A matching
    grant permits access only while now < expires_at; any matching revocation
    overrides all grants, including when the revoked grant has expired.
    Authorization is recomputed on each call without modifying the inputs.
    """
    if not isinstance(rows, list) or not isinstance(grants, list):
        raise ValueError("rows and grants must be lists")
    if not _text(recipient) or type(now) is not int:
        raise ValueError("recipient must be nonempty and now must be an integer")

    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != _ROW_KEYS:
            raise ValueError("invalid row schema")
        if not _text(row["case"]) or row["case"] in seen:
            raise ValueError("invalid or duplicate case ID")
        seen.add(row["case"])
        if (
            not isinstance(row["repo"], str)
            or re.fullmatch(r"[^/\s]+/[^/\s]+", row["repo"]) is None
            or not isinstance(row["language"], str)
            or row["language"] not in {"go", "rust"}
            or not isinstance(row["outcome"], str)
            or row["outcome"] not in _OUTCOMES
            or not _digest(row["evidence"])
            or not isinstance(row["scope"], str)
            or row["scope"] not in {"package", "subset", "repository"}
        ):
            raise ValueError("invalid row values")
        tags = row["failure_tags"]
        if (
            not isinstance(tags, list)
            or any(
                not isinstance(tag, str)
                or re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", tag) is None
                for tag in tags
            )
            or len(tags) != len(set(tags))
        ):
            raise ValueError("invalid failure tags")

    allowed = set()
    revoked = set()
    for grant in grants:
        if not isinstance(grant, dict) or grant.keys() != _GRANT_KEYS:
            raise ValueError("invalid grant schema")
        if (
            not _text(grant["case"])
            or not _digest(grant["evidence"])
            or not _text(grant["recipient"])
            or type(grant["expires_at"]) is not int
            or type(grant["revoked"]) is not bool
        ):
            raise ValueError("invalid grant values")
        if grant["recipient"] != recipient:
            continue
        key = (grant["case"], grant["evidence"])
        if grant["revoked"]:
            revoked.add(key)
        elif now < grant["expires_at"]:
            allowed.add(key)

    authorized = allowed - revoked
    return [
        row for row in sorted(rows, key=lambda row: row["case"])
        if row["outcome"] != "unverified"
        and (row["case"], row["evidence"]) in authorized
    ]
