"""Validate the saved benchmark samples and render median-of-trial results."""

import json
import math
import statistics
import sys
from pathlib import Path


def summarize(path):
    runs = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        key = row["adapter"], row["clients"]
        trial = row["trial"]
        group = runs.setdefault(key, {})
        if trial in group or row["verified"] != row["seed"] + row["samples"]:
            raise ValueError(f"Duplicate or unverified run {key} trial {trial}")
        for op in ("reads", "writes"):
            data = row[op]
            ns = sorted(data["ns"])
            if len(ns) != row["samples"] or min(ns) <= 0 or max(ns) > data["elapsed_ns"]:
                raise ValueError(f"Invalid samples for {key} trial {trial}")
            for field, calculated in (
                ("p50_ms", statistics.median(ns) / 1e6),
                ("p95_ms", ns[math.ceil(len(ns) * 0.95) - 1] / 1e6),
                ("ops_s", len(ns) * 1e9 / data["elapsed_ns"]),
            ):
                if not math.isclose(data[field], calculated):
                    raise ValueError(f"Incorrect {op} {field} for {key} trial {trial}")
        group[trial] = row

    for adapter in ("memshare", "langmem", "letta", "mem0", "graphiti"):
        for clients in (1, 4):
            trials = runs[adapter, clients]
            if set(trials) != {1, 2, 3}:
                raise ValueError("Expected three trials per configuration")
            rows = list(trials.values())
            if any(
                (r["seed"], r["samples"]) != (200, 100)
                or r["versions"] != rows[0]["versions"]
                or r["scope"] != rows[0]["scope"]
                for r in rows
            ):
                raise ValueError("Inconsistent workloads, versions or scope probes")
            cells = [adapter, str(clients)]
            for op in ("reads", "writes"):
                for field in ("p50_ms", "p95_ms", "ops_s"):
                    value = statistics.median(r[op][field] for r in rows)
                    cells.append(f"{value:,.0f}" if field == "ops_s" else f"{value:.3f}")
            cells.append(
                " + ".join(
                    f"{statistics.median(samples):.1f}"
                    for samples in zip(*(r["rss_mib"] for r in rows), strict=True)
                )
            )
            print("| " + " | ".join(cells) + " |")


if __name__ == "__main__":
    summarize(Path(sys.argv[1]))
