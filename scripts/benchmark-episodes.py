"""Run Graphiti's native episode batch lookup on the retrieval fixture."""

import argparse
import asyncio
import json
import math
import os
import random
import statistics
import tempfile
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from uuid import UUID

os.environ["GRAPHITI_TELEMETRY_ENABLED"] = "false"

from graphiti_core.driver.relate_driver import RelateDriver
from graphiti_core.nodes import EpisodeType, EpisodicNode


async def run(rows, samples, trial):
    with tempfile.TemporaryDirectory() as tmp:
        driver = await RelateDriver.open(str(Path(tmp) / "episodes"))
        try:
            await driver.graph_ops.build_indices_and_constraints(driver)
            ops = driver.episode_node_ops
            for start in range(1, rows + 1, 1000):
                nodes = [
                    EpisodicNode(uuid=str(UUID(int=n)), group_id="a",
                                 name="task_state" if n % 5 == 0 else "fact",
                                 content=str(n).ljust(128, "x"), source=EpisodeType.text,
                                 source_description="bench", valid_at=datetime.now(timezone.utc))
                    for n in range(start, min(rows + 1, start + 1000))
                ]
                await ops.save_bulk(driver, nodes)
            rng = random.Random(42 + trial)
            batches = [rng.sample(range(1, rows + 1), 100) for _ in range(samples + 3)]
            results = {}
            for name, cases in [("graphiti_batch", batches), ("graphiti_repeat", [batches[0]] * len(batches))]:
                timings = []
                for i, numbers in enumerate(cases):
                    ids = [str(UUID(int=n)) for n in numbers]
                    start = time.perf_counter_ns()
                    items = await ops.get_by_uuids(driver, ids, "a")
                    by_id = {r.uuid: (r.name, r.content) for r in items}
                    ordered = [by_id[k] for k in ids]
                    elapsed = time.perf_counter_ns() - start
                    if len(items) != 100 or ordered != [
                        ("task_state" if n % 5 == 0 else "fact", str(n).ljust(128, "x"))
                        for n in numbers
                    ]:
                        raise RuntimeError("unexpected batch")
                    if i >= 3:
                        timings.append(elapsed)
                results[name] = dict(
                    ns=timings, p50_ms=statistics.median(timings) / 1e6,
                    p95_ms=sorted(timings)[math.ceil(.95 * len(timings)) - 1] / 1e6)
            return dict(rows=rows, samples=samples, trial=trial, warmups=3, batch=100,
                        packages={p: version(p) for p in ("graphiti-core", "relate-db")},
                        results=results)
        finally:
            await driver.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=100000)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--trial", type=int, default=1)
    args = parser.parse_args()
    if args.rows < 100 or args.samples < 1 or args.trial < 1:
        parser.error("need at least 100 rows, one sample and a positive trial number")
    print(json.dumps(asyncio.run(run(args.rows, args.samples, args.trial))))
