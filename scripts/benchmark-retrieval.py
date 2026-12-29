"""Check equivalent recent-by-kind pages and ordered batches on local PostgreSQL."""

import argparse
import hashlib
import json
import math
import os
import random
import runpy
import secrets
import statistics
import subprocess
import time
from importlib.metadata import version
from pathlib import Path
from uuid import UUID

from langgraph.store.base import GetOp
from langgraph.store.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
db = runpy.run_path(str(ROOT / "scripts/benchmark-read.py"))
sql = db["sql"]
NS = ("a", "shared")
SIZE = 100
PAGE = 10
WARMUPS = 3


def key(n):
    return str(UUID(int=n))


def record(n):
    return (key(n), "task_state" if n % 5 == 0 else "fact", str(n).ljust(128, "x"))


def measure(call, cases):
    samples = []
    for i, case in enumerate(cases):
        expected = [record(n) for n in case]
        start = time.perf_counter_ns()
        actual = call([r[0] for r in expected])
        elapsed = time.perf_counter_ns() - start
        if actual != expected:
            raise RuntimeError(f"incorrect ID, order, kind or payload on iteration {i}")
        if i >= WARMUPS:
            samples.append(elapsed)
    return dict(ns=samples, p50_ms=statistics.median(samples) / 1e6,
                p95_ms=sorted(samples)[math.ceil(.95 * len(samples)) - 1] / 1e6)


def run(binary, rows, samples, trial):
    token = secrets.token_hex(32)
    with db["database"]() as (owner, runtime, role):
        env = dict(os.environ, MEMSHARE_DATABASE_URL=owner, MEMSHARE_BOOTSTRAP_TOKEN=token)
        subprocess.run([binary, "migrate"], env=env, stdout=subprocess.DEVNULL, check=True)
        subprocess.run([binary, "bootstrap", "--tenant", "a", "--workspace", "main",
                        "--user", "reader"], env=env, stdout=subprocess.DEVNULL, check=True)
        with PostgresStore.from_conn_string(owner) as admin:
            admin.setup()
        # Both stores have exactly the same logical rows and unique timestamps.
        # Direct loading and index builds are excluded from the read timings.
        fixture = f"""
            SELECT lpad(to_hex(n),32,'0')::uuid AS id,
                   CASE WHEN n%5=0 THEN 'task_state' ELSE 'fact' END AS kind,
                   rpad(n::text,128,'x') AS content,
                   timestamptz '2026-01-01 00:00:00+00' + n * interval '1 second' AS ts
            FROM generate_series(1,{rows}) n
        """
        sql(owner, f"""
            GRANT USAGE ON SCHEMA memshare,public TO {role};
            GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA memshare TO {role};
            GRANT EXECUTE ON FUNCTION memshare.authenticate_request(text) TO {role};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.store TO {role};
            SELECT set_config('memshare.tenant_id',id::text,false) FROM memshare.tenants;
            UPDATE memshare.tenant_limits SET max_memories={rows};
            INSERT INTO memshare.memories
              (tenant_id,id,workspace_id,scope,scope_id,creator_principal_id,kind,content,created_at,updated_at)
            SELECT w.tenant_id,f.id,w.id,'workspace',w.id,p.id,f.kind,f.content,f.ts,f.ts
              FROM memshare.workspaces w JOIN memshare.principals p USING (tenant_id)
              CROSS JOIN ({fixture}) f;
            INSERT INTO public.store(prefix,key,value,created_at,updated_at)
            SELECT 'a.shared',id::text,jsonb_build_object('kind',kind,'content',content),ts,ts
              FROM ({fixture}) f;
            VACUUM ANALYZE memshare.memories;
            VACUUM ANALYZE public.store;
        """)
        if sql(owner, "SELECT used_memories FROM memshare.tenant_limits") != str(rows):
            raise RuntimeError("incorrect usage after bulk load")

        pages = [range(rows - rows % 5, rows - rows % 5 - 5 * PAGE, -5)] * (samples + WARMUPS)
        rng = random.Random(42 + trial)
        batches = [rng.sample(range(1, rows + 1), SIZE) for _ in pages]
        results = {}

        def langgraph(indexed):
            with PostgresStore.from_conn_string(runtime) as store:
                def unpack(items):
                    return [(r.key, r.value["kind"], r.value["content"]) for r in items]

                def recent(_):
                    return unpack(store.search(NS, filter={"kind": "task_state"},
                                               limit=PAGE, refresh_ttl=False))

                def batch(ids):
                    return unpack(store.batch([GetOp(NS, k, refresh_ttl=False) for k in ids]))

                if indexed:
                    results["langgraph_indexed"] = measure(recent, pages)
                else:
                    results["langgraph_default"] = measure(recent, pages)
                    results["langgraph_batch"] = measure(batch, batches)
                    results["langgraph_repeat"] = measure(batch, [batches[0]] * len(batches))

        def memshare():
            with db["serve"](binary, runtime) as conn:
                def call(path, ids=None):
                    body = json.dumps({"ids": ids}) if ids else None
                    conn.request("POST" if ids else "GET", "/v1/memories" + path, body,
                                 {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                    response = conn.getresponse()
                    data = json.loads(response.read())
                    if response.status != 200:
                        raise RuntimeError(f"HTTP {response.status}")
                    return data

                def unpack(items):
                    return [(r["id"], r["kind"], r["content"]) for r in items]

                results["memshare_recent"] = measure(
                    lambda _: unpack(call(f"?kind=task_state&limit={PAGE}")["items"]), pages)
                results["memshare_batch"] = measure(
                    lambda ids: unpack(call("/batch-read", ids)["items"]), batches)
                results["memshare_serial"] = measure(
                    lambda ids: unpack([call("/" + k) for k in ids]), batches)
                results["memshare_repeat"] = measure(
                    lambda ids: unpack(call("/batch-read", ids)["items"]), [batches[0]] * len(batches))

        if trial % 2:
            memshare()
        langgraph(False)
        # For this single-namespace fixture a global kind/time index suffices.
        # Reconnect so cached plans cannot hide the optional expression index.
        sql(owner, """
            CREATE INDEX bench_kind_time ON public.store ((value->'kind'), updated_at DESC);
            ANALYZE public.store;
        """)
        langgraph(True)
        if not trial % 2:
            memshare()
        return dict(rows=rows, samples=samples, trial=trial, warmups=WARMUPS, page=PAGE,
                    batch=SIZE, postgres=sql(owner, "SHOW server_version"),
                    binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                    packages={p: version(p) for p in ("langgraph", "langgraph-checkpoint-postgres", "psycopg")},
                    index_bytes={idx: int(sql(owner, f"SELECT pg_relation_size('{idx}')"))
                                 for idx in ("memshare.memories_kind_page_idx", "public.bench_kind_time")},
                    results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/llm-memshare")
    parser.add_argument("--rows", type=int, default=100000)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--trial", type=int, default=1)
    args = parser.parse_args()
    if not SIZE <= args.rows <= 100_000_000 or not 1 <= args.samples <= 40 or args.trial < 1:
        parser.error("expected 100-100000000 rows, 1-40 samples and a positive trial number")
    print(json.dumps(run(args.binary.resolve(), args.rows, args.samples, args.trial)))
