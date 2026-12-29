"""Compare verified 100-ID batches, including MemShare HTTP and local Mem0."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import pickle
import random
import runpy
import secrets
import statistics
import subprocess
import tempfile
import time
from contextlib import AsyncExitStack
from importlib.metadata import version
from pathlib import Path
from uuid import UUID

peers = runpy.run_path(str(Path(__file__).with_name("benchmark-peers.py")))
peers["PACKAGES"]["chroma"] = ["chromadb"]


def record(n):
    return str(UUID(int=n)), "task_state" if n % 5 == 0 else "fact", str(n).ljust(128, "x")


async def letta(stack, tmp, rows):
    engine, orm, actor, service = await peers["open_letta"](stack, tmp, 1)
    async with engine.begin() as conn:
        for start in range(1, rows + 1, 2000):
            records = [record(n) for n in range(start, min(start + 2000, rows + 1))]
            await conn.execute(orm.Block.__table__.insert(), [
                dict(id="block-" + key, label=kind, value=text, organization_id=actor.organization_id)
                for key, kind, text in records
            ])
        await conn.exec_driver_sql("ANALYZE block")

    async def read(ids):
        blocks = await service.get_all_blocks_by_ids_async(["block-" + key for key in ids], actor)
        return [(b.id.removeprefix("block-"), b.label, b.value) for b in blocks]

    return {"letta": read}


async def mem0(stack, tmp, rows):
    from qdrant_client.local.persistence import CollectionPersistence
    from qdrant_client.models import PointStruct

    # Seed only our fresh temporary collection. Reopen through the official
    # client so no fixture code runs on the measured lookup path.
    async with AsyncExitStack() as setup:
        name = peers["open_mem0"](setup, tmp).vector_store.collection_name
    def points():
        for n in range(1, rows + 1):
            key, kind, text = record(n)
            point = PointStruct(id=key, vector={"": [10 ** -0.5] * 10},
                                payload=dict(user_id="a", kind=kind, data=text))
            yield CollectionPersistence.encode_key(key), pickle.dumps(point)

    db = CollectionPersistence(str(tmp / "qdrant" / "collection" / name))
    try:
        with db.storage:
            db.storage.executemany("INSERT INTO points (id, point) VALUES (?, ?)", points())
    finally:
        db.close()
    memory = peers["open_mem0"](stack, tmp)
    store = memory.vector_store
    if store.client.count(collection_name=name).count != rows:
        raise RuntimeError("incomplete local collection")

    async def read(ids):
        values = [memory.get(key) for key in ids]
        return [(v["id"], v["metadata"]["kind"], v["memory"]) for v in values]

    async def native(ids):
        points = store.client.retrieve(collection_name=store.collection_name, ids=ids,
                                       with_payload=True, with_vectors=False)
        if len(points) != len(ids):
            raise RuntimeError("unexpected point count")
        found = {v.id: v.payload for v in points}
        return [(key, found[key]["kind"], found[key]["data"]) for key in ids]

    return {"qdrant": native, "mem0_serial": read}


async def chroma(stack, tmp, rows):
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    import chromadb

    client = chromadb.PersistentClient(path=str(tmp / "chroma"))
    if hasattr(client, "close"):
        stack.callback(client.close)
    collection = client.create_collection("shared", embedding_function=None)
    for start in range(1, rows + 1, 4000):
        records = [record(n) for n in range(start, min(start + 4000, rows + 1))]
        collection.add(ids=[key for key, _, _ in records],
                       embeddings=[[10 ** -0.5] * 10] * len(records),
                       documents=[text for _, _, text in records],
                       metadatas=[{"kind": kind} for _, kind, _ in records])
    if collection.count() != rows:
        raise RuntimeError("incorrect Chroma fixture size")

    async def read(ids):
        result = collection.get(ids=ids, include=["metadatas", "documents"])
        found = {key: (metadata["kind"], content) for key, metadata, content in
                 zip(result["ids"], result["metadatas"], result["documents"], strict=True)}
        return [(key, *found[key]) for key in ids]

    return {"chroma": read}


async def memshare(stack, args, metadata, batches, results):
    db = runpy.run_path(str(Path(__file__).with_name("benchmark-read.py")))
    sql = db["sql"]
    owner, runtime, role = stack.enter_context(db["database"]())
    token = secrets.token_hex(32)
    binary = args.binary.resolve()
    env = dict(os.environ, MEMSHARE_DATABASE_URL=owner, MEMSHARE_BOOTSTRAP_TOKEN=token)
    subprocess.run([binary, "migrate"], env=env, stdout=subprocess.DEVNULL, check=True)
    output = subprocess.check_output([binary, "bootstrap", "--tenant", "a", "--workspace",
                                      "main", "--user", "reader"], env=env, text=True)
    fixture = dict(line.split("=", 1) for line in output.splitlines() if "_id=" in line)
    sql(owner, f"""
        GRANT USAGE ON SCHEMA memshare TO {role};
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA memshare TO {role};
        GRANT EXECUTE ON FUNCTION memshare.authenticate_request(text) TO {role};
        SELECT set_config('memshare.tenant_id',id::text,false) FROM memshare.tenants;
        UPDATE memshare.tenant_limits SET max_memories={args.rows};
        INSERT INTO memshare.memories
            (tenant_id,id,workspace_id,scope,scope_id,creator_principal_id,kind,content)
        SELECT w.tenant_id,lpad(to_hex(n),32,'0')::uuid,w.id,'workspace',w.id,p.id,
               CASE WHEN n%5=0 THEN 'task_state' ELSE 'fact' END,rpad(n::text,128,'x')
          FROM memshare.workspaces w JOIN memshare.principals p USING (tenant_id)
          CROSS JOIN generate_series(1,{args.rows}) n;
        VACUUM ANALYZE memshare.memories;
    """)
    cache = dict(MEMSHARE_CACHE_TENANT=fixture["tenant_id"],
                 MEMSHARE_CACHE_WORKSPACE=fixture["workspace_id"], MEMSHARE_CACHE_MIB="384")
    if args.embedded:
        driver = binary.parent / "examples/embedded_content"
        driver_env = dict(os.environ, **cache, MEMSHARE_DATABASE_URL=runtime, BENCH_TOKEN=token)
        samples = json.loads(subprocess.check_output(
            [driver], input=json.dumps(batches), env=driver_env, text=True))
        for phase, timings in zip(("batch", "repeat"), samples, strict=True):
            if len(timings) != args.samples:
                raise RuntimeError("incorrect embedded sample count")
            results[f"memshare_embedded_{phase}"] = summarize(timings)
        count = 2 * len(batches)
        if sql(owner, "SELECT count(*) FROM memshare.audit_events WHERE action='memory.batch_read'") != str(count):
            raise RuntimeError("unexpected embedded audit count")
        metadata.update(binary_sha256=hashlib.sha256(driver.read_bytes()).hexdigest(),
                        postgres=sql(owner, "SHOW server_version"), cache_mib=384,
                        hits=count, audits=count)
        return {}
    start = time.monotonic()

    def ready(pid):
        metadata.update(startup_s=time.monotonic() - start,
                        rss_kib=int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)])))

    conn = stack.enter_context(db["serve"](binary, runtime, cache=cache, on_start=ready))
    metadata.update(binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                    postgres=sql(owner, "SHOW server_version"), cache_mib=384)
    if args.settle:
        time.sleep(args.settle)
        metadata.update(settle_s=args.settle)

    async def read(ids):
        conn.request("POST", "/v1/memories/batch-read?view=content", json.dumps({"ids": ids}),
                     {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = conn.getresponse()
        data = json.loads(response.read())
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {data}")
        return [(r["id"], r["kind"], r["content"]) for r in data["items"]]

    def verify():
        conn.request("GET", "/metrics")
        metrics = conn.getresponse().read().decode().splitlines()
        count = (4 if args.sdk else 2) * (args.samples + 3)
        if f"memshare_workspace_batch_hits_total {count}" not in metrics:
            raise RuntimeError("unexpected cache miss")
        if sql(owner, "SELECT count(*) FROM memshare.audit_events WHERE action='memory.batch_read'") != str(count):
            raise RuntimeError("unexpected audit count")
        metadata.update(hits=count, audits=count)

    stack.callback(verify)
    if args.sdk:
        sdk = binary.parent / "examples/benchmark_content"
        metadata.update(sdk_sha256=hashlib.sha256(sdk.read_bytes()).hexdigest())
        sdk_env = dict(os.environ, BENCH_ENDPOINT=f"http://127.0.0.1:{conn.port}", BENCH_TOKEN=token)
        samples = json.loads(subprocess.check_output(
            [sdk], input=json.dumps(batches), env=sdk_env, text=True))
        for phase, timings in zip(("batch", "repeat"), samples, strict=True):
            if len(timings) != args.samples:
                raise RuntimeError("incorrect SDK sample count")
            results[f"memshare_sdk_{phase}"] = summarize(timings)
    return {"memshare_content": read}


def summarize(timings):
    return dict(ns=timings, p50_ms=statistics.median(timings) / 1e6,
                p95_ms=sorted(timings)[math.ceil(.95 * len(timings)) - 1] / 1e6)


async def run(args):
    os.environ.update(LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false",
                      OTEL_SDK_DISABLED="true")
    rng = random.Random(42 + args.trial)
    batches = [rng.sample(range(1, args.rows + 1), 100) for _ in range(args.samples + 3)]
    metadata = {}
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        async with AsyncExitStack() as stack:
            if args.adapter == "memshare":
                adapters = await memshare(stack, args, metadata, batches, results)
            else:
                loader = {"letta": letta, "mem0": mem0, "chroma": chroma}[args.adapter]
                adapters = await loader(stack, Path(tmp), args.rows)
            for name, read in adapters.items():
                for phase, cases in (("batch", batches), ("repeat", [batches[0]] * len(batches))):
                    timings = []
                    for index, numbers in enumerate(cases):
                        expected = [record(n) for n in numbers]
                        ids = [row[0] for row in expected]
                        start = time.perf_counter_ns()
                        actual = await read(ids)
                        elapsed = time.perf_counter_ns() - start
                        if actual != expected:
                            raise RuntimeError(f"ID, content, kind or order mismatch for {name}")
                        if index >= 3:
                            timings.append(elapsed)
                    results[f"{name}_{phase}"] = summarize(timings)
    return dict(rows=args.rows, trial=args.trial, samples=args.samples, warmups=3, batch=100,
                packages={p: version(p) for p in peers["PACKAGES"].get(args.adapter, [])},
                results=results, **metadata)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("adapter", choices=["letta", "mem0", "chroma", "memshare"])
    parser.add_argument("--binary", type=Path, default=Path(__file__).resolve().parents[1] / "target/release/llm-memshare")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--sdk", action="store_true", help="also time the Rust SDK before Python HTTP")
    parser.add_argument("--embedded", action="store_true", help="time the in-process Axum router only")
    parser.add_argument("--settle", type=int, default=0, help="seconds to wait after preload before timing")
    parser.add_argument("--rows", type=int, default=100000)
    parser.add_argument("--trial", type=int, default=1)
    args = parser.parse_args()
    if (args.sdk or args.settle or args.embedded) and args.adapter != "memshare":
        parser.error("--sdk, --embedded and --settle require the memshare adapter")
    if args.embedded and (args.sdk or args.settle):
        parser.error("run --embedded separately")
    if args.adapter == "memshare" and args.rows > 1_000_000:
        parser.error("only one million IDs fit in the benchmark snapshot")
    if args.rows < 100 or args.trial < 1 or not 1 <= args.samples <= 1000:
        parser.error("need at least 100 rows, a positive trial number and 1-1000 samples")
    print(json.dumps(asyncio.run(run(args))))
