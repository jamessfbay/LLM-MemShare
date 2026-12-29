"""Validate retrieval samples and recompute median-of-trial latencies."""
import json
import math
import statistics
import sys
from pathlib import Path


def validate(path):
    groups = {}
    profiles = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        profile = set(row["results"])
        if "memshare_content_batch" in profile or "memshare_embedded_batch" in profile:
            expected = {"memshare_content_batch", "memshare_content_repeat"}
            if "memshare_embedded_batch" in profile:
                expected = {"memshare_embedded_batch", "memshare_embedded_repeat"}
            elif row.get("sdk_sha256"):
                expected.update({"memshare_sdk_batch", "memshare_sdk_repeat"})
            requests = len(expected) * (row["samples"] + row["warmups"])
            if row["hits"] != requests or row["audits"] != requests or not row["binary_sha256"]:
                raise ValueError("Incomplete cache hit or audit coverage")
        elif "chroma_batch" in profile:
            expected = {"chroma_batch", "chroma_repeat"}
        elif "letta_batch" in profile:
            expected = {"letta_batch", "letta_repeat"}
        elif "mem0_serial_batch" in profile:
            expected = {"qdrant_batch", "qdrant_repeat", "mem0_serial_batch", "mem0_serial_repeat"}
        elif "graphiti_batch" in profile:
            expected = {"graphiti_batch"}
            if "graphiti_repeat" in profile:
                expected.add("graphiti_repeat")
        else:
            expected = {
                "langgraph_default", "langgraph_indexed", "langgraph_batch",
                "memshare_recent", "memshare_batch", "memshare_serial",
            }
            if "memshare_repeat" in profile:
                expected.update({"langgraph_repeat", "memshare_repeat"})
            if row["page"] != 10 or not row["binary_sha256"]:
                raise ValueError("Unexpected page size or missing build identity")
        if profile != expected or profiles.setdefault(row["rows"], profile) != profile:
            raise ValueError("Missing or inconsistent operations")
        for operation, sample in row["results"].items():
            key = row["rows"], operation
            group = groups.setdefault(key, {})
            trial = row["trial"]
            if trial in group or row["batch"] != 100 or row["warmups"] != 3:
                raise ValueError(f"Invalid trial for {key}")
            ns = sorted(sample["ns"])
            if len(ns) != row["samples"] or not 1 <= len(ns) <= 1000 or min(ns) <= 0:
                raise ValueError(f"Incorrect samples for {key}")
            p50 = statistics.median(ns) / 1e6
            p95 = ns[math.ceil(len(ns) * .95) - 1] / 1e6
            if not math.isclose(p50, sample["p50_ms"]) or not math.isclose(p95, sample["p95_ms"]):
                raise ValueError(f"Invalid summary for {key}")
            group[trial] = (p50, p95, row["packages"], row.get("binary_sha256"), row.get("page"),
                            row["samples"], row.get("sdk_sha256"), row.get("settle_s"),
                            row.get("cache_mib"), row.get("postgres"))
    if not groups:
        raise ValueError("No benchmark records")
    for (size, op), trials in groups.items():
        if set(trials) != {1, 2, 3} or any(v[2:] != trials[1][2:] for v in trials.values()):
            raise ValueError(f"Missing or inconsistent trials for {size} {op}")
    return groups


def summarize(path):
    for (size, op), trials in sorted(validate(path).items()):
        medians = [statistics.median(v[i] for v in trials.values()) for i in (0, 1)]
        print(f"| {size:,} | {op} | {medians[0]:.3f} | {medians[1]:.3f} |")


def compare():
    """Render the README table from the matched ten-sample series."""
    paths = [
        ("MemShare, embedded Rust with preloaded content", "embedded-ten", "memshare_embedded"),
        ("Mem0 2.2.1, 100 local get calls", "mem0", "mem0_serial"),
        ("Chroma 1.5.9, persistent collection", "chroma", "chroma"),
        ("LangGraph PostgresStore 3.3.0, native batch", "retrieval", "langgraph"),
        ("Letta 0.16.8, core memory blocks", "letta", "letta"),
        ("Graphiti 1.0.1, embedded Relate 1.0.1", "episodes", "graphiti"),
    ]
    print("| Integration and raw samples | Changing IDs (ms) | Same IDs (ms) | Changing / same latency vs. MemShare |")
    print("| --- | ---: | ---: | ---: |")
    baseline = None
    for label, stem, operation in paths:
        path = Path("docs/benchmarks") / f"{stem}-million.jsonl"
        groups = validate(Path(__file__).resolve().parents[1] / path)
        values = []
        for phase in ("batch", "repeat"):
            trials = groups[1_000_000, f"{operation}_{phase}"]
            if trials[1][5] != 10:
                raise ValueError(f"Expected ten samples per trial in {path}")
            values.append(statistics.median(t[0] for t in trials.values()))
        if baseline is None:
            baseline = values
        ratios = " / ".join(f"{v / ref:,.2f}×" for v, ref in zip(values, baseline, strict=True))
        print(f"| [{label}]({path.as_posix()}) | {values[0]:,.3f} | {values[1]:,.3f} | {ratios} |")


if __name__ == "__main__":
    if sys.argv[1:] == ["--compare"]:
        compare()
    else:
        for filename in sys.argv[1:]:
            summarize(Path(filename))
