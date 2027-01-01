"""Index historical replay fixtures only. Never cache live authorization."""
from types import MappingProxyType


def snapshot(rows, allowed):
    """Accept only well-formed positive historical fixtures.

    Validate every row using the original single-grant policy. A revoked
    fixture or invalid grant makes the complete snapshot unusable.
    """
    if type(rows) is not list:
        raise ValueError("invalid grant fixture")
    expiry = {}
    for row in rows:
        if type(row) is not dict or type(row.get("expires_at")) is not int:
            raise ValueError("invalid grant fixture")
        key = tuple(row.get(k) for k in ("case","scope","receipt","recipient"))
        end = row["expires_at"]
        if not allowed([row], *key, end-1):
            raise ValueError("invalid grant fixture")
        expiry[key] = max(expiry.get(key,end),end)
    return MappingProxyType(expiry)


def permits(index, case, scope, pin, recipient, now):
    key = case,scope,pin,recipient
    if type(now) is not int or any(type(value) is not str for value in key):
        return False
    return index.get(key,now) > now
