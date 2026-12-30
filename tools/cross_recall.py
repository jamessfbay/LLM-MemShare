"""Aggregate exact-bucket recall across disjoint repositories, in memory only."""

import json
import sys


ARMS = ("hybrid", "semantic", "graph")


def require(condition):
    if not condition:
        raise ValueError("invalid request")


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def reject_constant(value):
    raise ValueError("invalid request")


def validate_row(row, memory):
    fields = {"id", "group", "bucket"}
    if memory:
        fields.add("hits")
    require(isinstance(row, dict) and row.keys() == fields)
    for field in ("id", "group", "bucket"):
        require(isinstance(row[field], str) and bool(row[field].strip()))
    if memory:
        hits = row["hits"]
        require(isinstance(hits, dict) and hits.keys() == set(ARMS))
        require(all(type(hits[arm]) is int and hits[arm] in (0, 1)
                    for arm in ARMS))


def cross_recall(request):
    """Validate the entire request before computing any aggregate."""
    require(isinstance(request, dict) and request.keys() == {"history", "targets"})
    history, targets = request["history"], request["targets"]
    require(isinstance(history, list) and isinstance(targets, list))
    for row in history:
        validate_row(row, True)
    for row in targets:
        validate_row(row, False)
    for field in ("id", "group"):
        require({row[field] for row in history}.isdisjoint(
            row[field] for row in targets))

    buckets = {}
    for row in history:
        aggregate = buckets.setdefault(row["bucket"], {
            "support": 0, "repos": set(),
            "hits": dict.fromkeys(ARMS, 0),
            "losses": {"semantic": 0, "graph": 0},
        })
        aggregate["support"] += 1
        aggregate["repos"].add(row["group"])
        for arm in ARMS:
            aggregate["hits"][arm] += row["hits"][arm]
        for arm in ("semantic", "graph"):
            aggregate["losses"][arm] += int(
                row["hits"]["hybrid"] == 1 and row["hits"][arm] == 0)

    recalls = []
    for target in targets:
        aggregate = buckets.get(target["bucket"])
        recalls.append({
            "id": target["id"],
            "support": aggregate["support"] if aggregate else 0,
            "repos": len(aggregate["repos"]) if aggregate else 0,
            "hits": dict(aggregate["hits"]) if aggregate else dict.fromkeys(ARMS, 0),
            "losses": dict(aggregate["losses"]) if aggregate else {
                "semantic": 0, "graph": 0},
        })
    return {"recalls": recalls}


def main():
    try:
        require(len(sys.argv) == 1)
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"),
                             object_pairs_hook=unique_object,
                             parse_constant=reject_constant)
        result = cross_recall(request)
    except (ValueError, TypeError, RecursionError):
        print('{"error":"invalid request"}')
        return 1
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
