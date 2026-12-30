"""Evaluate decision grants without I/O, mutation, or retained data."""


_KEYS = frozenset({"case", "scope", "receipt", "recipient", "expires_at", "revoked"})


def _nonempty_string(value):
    return type(value) is str and bool(value.strip())


def _receipt(value):
    return (type(value) is str and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def allowed(grants, case, scope, receipt, recipient, now):
    """Return whether an unexpired grant authorizes the exact requested target.

    Malformed input anywhere denies access. Matching revocations deny access
    even after their expiry. Expiry is exclusive; only built-in data types are
    accepted. The caller supplies epoch seconds, including the current time.
    """
    if (type(grants) is not list or type(now) is not int
            or not all(_nonempty_string(value) for value in (case, scope, recipient))
            or not _receipt(receipt)):
        return False

    matched = False
    for grant in grants:
        if (type(grant) is not dict
                or any(type(key) is not str for key in grant)
                or grant.keys() != _KEYS):
            return False
        if (not all(_nonempty_string(grant[key]) for key in ("case", "scope", "recipient"))
                or not _receipt(grant["receipt"])
                or type(grant["expires_at"]) is not int
                or type(grant["revoked"]) is not bool):
            return False
        if (grant["case"], grant["scope"], grant["receipt"], grant["recipient"]) != (
                case, scope, receipt, recipient):
            continue
        if grant["revoked"]:
            return False
        if grant["expires_at"] > now:
            matched = True
    return matched
