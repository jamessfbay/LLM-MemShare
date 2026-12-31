"""Fail-closed lineage checks for offline strategy reviews."""

from collections.abc import Callable


def _valid_id(value):
    return type(value) is str and bool(value.strip())


def authorize(
    root: str, parents: dict[str, list[str]], allowed: Callable[[str], bool]
) -> bool:
    """Require explicit approval of the root and every reachable ancestor.

    Leaves must have an explicit empty list. Validate the full reachable
    lineage before consulting the callback, once per distinct node per call.
    """
    if (not _valid_id(root) or type(parents) is not dict or not callable(allowed)
            or not all(_valid_id(key) for key in parents)):
        return False

    # Iterative DFS: a back edge into the active path is a cycle, but a
    # completed ancestor shared by multiple branches is valid.
    active = set()
    complete = set()
    stack = [(root, False)]
    while stack:
        node, leaving = stack.pop()
        if leaving:
            active.remove(node)
            complete.add(node)
            continue
        if node in complete:
            continue
        if node in active:
            return False
        dependencies = parents.get(node)
        if type(dependencies) is not list or not all(map(_valid_id, dependencies)):
            return False
        active.add(node)
        stack.append((node, True))
        stack.extend((parent, False) for parent in dependencies)

    try:
        return all(allowed(node) is True for node in complete)
    except Exception:
        # An unavailable grant source must never become an implicit approval.
        return False


def authorize_review(
    root: str,
    parents: dict[str, list[str]],
    receipts: dict[str, str],
    grants: list[dict],
    recipient: str,
    now: int,
) -> bool:
    """Check exact review grants against caller-verified receipts at epoch now."""
    # Keep authorize usable by standalone file loaders without a tools package.
    from .decision_grant import allowed

    if type(receipts) is not dict or not all(_valid_id(key) for key in receipts):
        return False

    def can_review(node):
        return allowed(grants, node, "review", receipts.get(node), recipient, now)

    return authorize(root, parents, can_review)
