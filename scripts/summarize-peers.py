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
        key = row["adapter"], row["clients"], row.get("background_rows", 0), row.get("build")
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

    if any(key[3] for key in runs):
        if any(key[0] != "memshare" or key[3] not in ("baseline", "candidate") for key in runs):
            raise ValueError("Use separate files for peer and paired MemShare runs")
        for clients, background in sorted({key[1:3] for key in runs}):
            pair = [runs["memshare", clients, background, label] for label in ("baseline", "candidate")]
            if pair[0][1]["scope"] != pair[1][1]["scope"]:
                raise ValueError("Access probes differ between builds")
            if pair[0][1]["versions"] == pair[1][1]["versions"]:
                raise ValueError("Identical binaries in paired trial")
            for label, trials in zip(("baseline", "candidate"), pair):
                if background == 1_000_000:
                    render([label, str(background), str(clients)], trials, count=1, workload=(40, 40))
                else:
                    render([label, str(background), str(clients)], trials)
    else:
        for adapter in ("memshare", "langmem", "letta", "mem0", "graphiti"):
            for clients in (1, 4):
                render([adapter, str(clients)], runs[adapter, clients, 0, None])


def render(cells, trials, count=3, workload=(200, 100)):
    if set(trials) != set(range(1, count + 1)):
        raise ValueError(f"Expected {count} trials per configuration")
    rows = list(trials.values())
    if any(
        (r["seed"], r["samples"]) != workload
        or r["versions"] != rows[0]["versions"]
        or r["scope"] != rows[0]["scope"]
        for r in rows
    ):
        raise ValueError("Inconsistent workloads, versions or scope probes")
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
