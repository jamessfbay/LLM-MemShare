"""One isolated process per adapter and concurrency level. See docs/BENCHMARKS.md."""

import argparse
import asyncio
import http.client
import json
import math
import os
import random
import runpy
import secrets
import statistics
import subprocess
import tempfile
import threading
import time
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
helpers = runpy.run_path(str(ROOT / "scripts/benchmark-read.py"))


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


async def memshare(stack, tmp, clients, processes, *, binary, background_rows, capacity):
    owner, runtime, role = stack.enter_context(helpers["database"]())
    token = secrets.token_hex(32)
    env = dict(os.environ, MEMSHARE_DATABASE_URL=owner, MEMSHARE_BOOTSTRAP_TOKEN=token)

    def cli(*args):
        output = subprocess.check_output([binary, *args], env=env, text=True)
        return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)

    cli("migrate")
    helpers["sql"](
        owner,
        f"""
        GRANT USAGE ON SCHEMA memshare TO {role};
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA memshare TO {role};
        GRANT EXECUTE ON FUNCTION memshare.authenticate_request(text) TO {role};
    """,
    )
    ws = cli("bootstrap", "--tenant", "a", "--workspace", "main", "--user", "a")["workspace_id"]
    if background_rows:
        helpers["sql"](owner, f"""
            SELECT set_config('memshare.tenant_id', id::text, false) FROM memshare.tenants;
            UPDATE memshare.tenant_limits SET max_memories = {capacity};
            INSERT INTO memshare.memories
                (tenant_id,id,workspace_id,scope,scope_id,creator_principal_id,kind,content)
            SELECT w.tenant_id,gen_random_uuid(),w.id,'workspace',w.id,p.id,'fact',
                   'Background ' || n || ' ' || repeat('shared context ', 8)
              FROM memshare.workspaces w JOIN memshare.principals p USING (tenant_id)
              CROSS JOIN generate_series(1,{background_rows}) AS n;
        """)
        helpers["sql"](owner, "VACUUM ANALYZE memshare.memories")
    other = cli("provision-tenant", "--tenant", "b", "--workspace", "main", "--user", "b")
    conn = stack.enter_context(
        helpers["serve"](
            binary,
            runtime,
            connections=clients,
            on_start=lambda pid: processes.append(psutil.Process(pid)),
        )
    )
    pool = [conn]
    for _ in range(1, clients):
        extra = http.client.HTTPConnection(conn.host, conn.port, timeout=30)
        stack.callback(extra.close)
        pool.append(extra)

    def call(worker, auth, method, path, body=None, status=200):
        headers = {"Authorization": "Bearer " + auth, "Content-Type": "application/json"}
        if method == "POST":
            headers["Idempotency-Key"] = secrets.token_hex(16)
        c = pool[worker]
        c.request(method, "/v1/" + path, json.dumps(body) if body else None, headers)
        response = c.getresponse()
        data = json.loads(response.read())
        check(response.status == status, f"{method} {path} returned {response.status}")
        return data

    a, b = [
        call(0, token, "POST", "agents", dict(name=name, workspace_id=ws), 201)
        for name in ("writer", "reader")
    ]
    scope = dict(workspace_id=ws, scope="workspace", scope_id=ws)

    def grant(agent, actions):
        return call(
            0,
            token,
            "POST",
            "grants",
            dict(**scope, subject_principal_id=agent["principal_id"], actions=actions),
            201,
        )["id"]

    grant(a, ["write", "read"])

    async def write(worker, text):
        body = dict(**scope, content=text, kind="fact", source={})
        return (await asyncio.to_thread(call, worker, a["token"], "POST", "memories", body, 201))["id"]

    async def read(worker, key):
        return (await asyncio.to_thread(call, worker, a["token"], "GET", "memories/" + key))["content"]

    async def probe(key, text):
        path = "memories/" + key
        call(0, other["token"], "GET", path, status=404)
        call(0, b["token"], "GET", path, status=404)
        gid = grant(b, ["read"])
        check(call(0, b["token"], "GET", path)["content"] == text, "agent grant failed")
        call(0, token, "DELETE", "grants/" + gid)
        call(0, b["token"], "GET", path, status=404)
        return "other tenant denied; second agent denied, granted, then revoked"

    return write, read, probe


async def langmem(stack, tmp, clients, processes):
    from langgraph.store.postgres import PostgresStore
    from langmem import create_manage_memory_tool

    owner, runtime, role = stack.enter_context(helpers["database"]())
    with PostgresStore.from_conn_string(owner) as admin:
        admin.setup()
    helpers["sql"](
        owner,
        f"GRANT USAGE ON SCHEMA public TO {role}; "
        f"GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {role}",
    )
    stores = [stack.enter_context(PostgresStore.from_conn_string(runtime)) for _ in range(clients)]
    tools = [create_manage_memory_tool(("a", "shared"), store=s) for s in stores]

    async def write(worker, text):
        result = await asyncio.to_thread(tools[worker].invoke, {"action": "create", "content": text})
        return result.split()[-1]

    async def read(worker, key):
        return (await asyncio.to_thread(stores[worker].get, ("a", "shared"), key)).value["content"]

    async def probe(key, text):
        with PostgresStore.from_conn_string(runtime) as second:
            check(second.get(("b", "shared"), key) is None, "unexpected namespace result")
            check(second.get(("a", "shared"), key).value["content"] == text, "shared read failed")
        return "other namespace empty; second connection read same namespace"

    return write, read, probe


def open_mem0(stack, tmp):
    os.environ.update(MEM0_DIR=str(tmp), MEM0_TELEMETRY="false")
    from mem0 import Memory
    from mem0.embeddings.mock import MockEmbeddings

    offline = {
        "provider": "openai",
        "config": {"api_key": "offline", "openai_base_url": "http://127.0.0.1:1/v1"},
    }
    memory = Memory.from_config(
        {
            "vector_store": {
                "provider": "qdrant",
                "config": {"path": str(tmp / "qdrant"), "embedding_model_dims": 10, "on_disk": True},
            },
            "history_db_path": str(tmp / "history.db"),
            "llm": offline,
            "embedder": offline,
        }
    )
    memory.embedding_model = MockEmbeddings()
    stack.callback(memory.vector_store.client.close)
    stack.callback(memory.db.close)
    return memory


async def mem0(stack, tmp, clients, processes):
    memory = open_mem0(stack, tmp)
    lock = threading.Lock()

    def add(text):
        # The embedded Qdrant client shares mutable local indexes.
        with lock:
            return memory.add(text, user_id="a", infer=False)["results"][0]["id"]

    async def write(worker, text):
        return await asyncio.to_thread(add, text)

    async def read(worker, key):
        return (await asyncio.to_thread(memory.get, key))["memory"]

    async def probe(key, text):
        for user, expected in [("b", False), ("a", True)]:
            rows = memory.get_all(filters={"user_id": user}, top_k=10)["results"]
            check(any(r["id"] == key for r in rows) == expected, "user filter mismatch")
        return "user filters partition lists; get(id) has no caller parameter"

    return write, read, probe


async def graphiti(stack, tmp, clients, processes):
    from graphiti_core.driver.relate_driver import RelateDriver
    from graphiti_core.errors import NodeNotFoundError
    from graphiti_core.nodes import EpisodeType, EpisodicNode

    driver = await RelateDriver.open(str(tmp / "episodes"))
    stack.push_async_callback(driver.close)
    ops = driver.episode_node_ops

    async def write(worker, text):
        node = EpisodicNode(
            name="fact",
            group_id="a",
            source=EpisodeType.text,
            source_description="bench",
            content=text,
            valid_at=datetime.now(timezone.utc),
        )
        await ops.save(driver, node)
        return node.uuid

    async def read(worker, key):
        return (await ops.get_by_uuid(driver, key, "a")).content

    async def probe(key, text):
        try:
            await ops.get_by_uuid(driver, key, "b")
        except NodeNotFoundError:
            check(await read(0, key) == text, "same group read failed")
            return "other group not found; same group readable"
        raise RuntimeError("unexpected group result")

    return write, read, probe


async def open_letta(stack, tmp, clients):
    owner, runtime, role = stack.enter_context(helpers["database"]())
    os.environ.update(
        LETTA_DIR=str(tmp),
        LETTA_PG_URI=runtime + "?ssl=disable",
        LETTA_PG_POOL_SIZE=str(clients),
        LETTA_TELEMETRY_ENABLED="false",
    )
    from letta import orm
    from letta.schemas.user import User
    from letta.server.db import engine
    from letta.services.block_manager import BlockManager

    check(engine.url.database == owner.rsplit("/", 1)[1], "unexpected Letta database")
    stack.push_async_callback(engine.dispose)
    helpers["sql"](owner, f"GRANT USAGE, CREATE ON SCHEMA public TO {role}")
    tables = [
        m.__table__ for m in (orm.Organization, orm.User, orm.Block, orm.BlockHistory, orm.BlocksTags)
    ]
    async with engine.begin() as conn:
        await conn.run_sync(orm.Base.metadata.create_all, tables=tables)
        for org in ("a", "b"):
            await conn.execute(
                orm.Organization.__table__.insert().values(
                    id="org-" + org, name=org, privileged_tools=False
                )
            )
    actor = User(name="writer", organization_id="org-a")
    service = BlockManager()
    return engine, orm, actor, service


async def letta(stack, tmp, clients, processes):
    _, _, actor, service = await open_letta(stack, tmp, clients)
    from letta.schemas.block import Block
    from letta.schemas.user import User

    async def write(worker, text):
        return (await service.create_or_update_block_async(Block(label="fact", value=text), actor)).id

    async def read(worker, key):
        return (await service.get_block_by_id_async(key, actor)).value

    async def probe(key, text):
        for org in ("b", "a"):
            result = await service.get_block_by_id_async(
                key, User(name="reader", organization_id="org-" + org)
            )
            check(result is None if org == "b" else result.value == text, "organization mismatch")
        return "other organization not found; second same-organization actor read block"

    return write, read, probe


ADAPTERS = {"memshare": memshare, "langmem": langmem, "graphiti": graphiti, "mem0": mem0, "letta": letta}
PACKAGES = {
    "langmem": ["langmem", "langgraph", "langgraph-checkpoint-postgres", "psycopg"],
    "graphiti": ["graphiti-core", "relate-db"],
    "mem0": ["mem0ai", "qdrant-client"],
    "letta": ["letta", "asyncpg", "sqlalchemy"],
}


def payload(i):
    return f"Shared project record {i:08d} ".ljust(127, "x") + "."


async def phase(count, clients, operation):
    timings = [0] * count

    async def worker(index):
        for i in range(index, count, clients):
            start = time.perf_counter_ns()
            await operation(index, i)
            timings[i] = time.perf_counter_ns() - start

    start = time.perf_counter_ns()
    async with asyncio.TaskGroup() as group:
        for i in range(clients):
            group.create_task(worker(i))
    elapsed = time.perf_counter_ns() - start
    return dict(
        ns=timings,
        elapsed_ns=elapsed,
        ops_s=count * 1e9 / elapsed,
        p50_ms=statistics.median(timings) / 1e6,
        p95_ms=sorted(timings)[math.ceil(count * 0.95) - 1] / 1e6,
    )


async def main(args):
    processes = [psutil.Process()]
    versions = {pkg: version(pkg) for pkg in PACKAGES.get(args.adapter, [])}
    options = {}
    if args.adapter == "memshare":
        import hashlib

        binary = Path(os.environ.get("MEMSHARE_BENCH_BINARY", ROOT / "target/release/llm-memshare")).resolve()
        versions["binary_sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
        options = dict(binary=binary, background_rows=args.background_rows,
                       capacity=args.background_rows + args.seed + args.samples)
    with tempfile.TemporaryDirectory() as tmp:
        async with AsyncExitStack() as stack:
            write, read, probe = await ADAPTERS[args.adapter](stack, Path(tmp), args.clients, processes, **options)
            keys = [None] * (args.seed + args.samples)
            texts = [payload(i) for i in range(len(keys))]

            async def insert(worker, i):
                keys[i] = await write(worker, texts[i])

            async def verify(worker, i):
                check(await read(worker, keys[i]) == texts[i], f"bad record {i}")

            await insert(0, 0)
            scope = await probe(keys[0], texts[0])
            for i in range(1, args.seed):
                await insert(i % args.clients, i)
            for i in range(args.clients * 2):
                await verify(i % args.clients, i)
            order = random.Random(42).sample(range(args.seed), args.samples)
            reads = await phase(args.samples, args.clients, lambda w, i: verify(w, order[i]))
            writes = await phase(args.samples, args.clients, lambda w, i: insert(w, args.seed + i))
            rss = [round(p.memory_info().rss / 1048576, 2) for p in processes]
            check(len(set(keys)) == len(keys) and all(keys), "duplicate or missing IDs")
            for i in range(len(keys)):
                await verify(i % args.clients, i)
            print(
                json.dumps(
                    dict(
                        **{k: v for k, v in vars(args).items() if v is not None},
                        versions=versions,
                        scope=scope,
                        verified=len(keys),
                        rss_mib=rss,
                        reads=reads,
                        writes=writes,
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("adapter", choices=ADAPTERS)
    parser.add_argument("--clients", type=int, choices=[1, 4], default=1)
    parser.add_argument("--seed", type=int, default=200)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--trial", type=int, default=1)
    parser.add_argument("--build", choices=("baseline", "candidate"),
                        help="label the binary for paired MemShare trials")
    parser.add_argument("--background-rows", type=int, default=0,
                        help="preload additional untimed memories in the MemShare tenant")
    args = parser.parse_args()
    if args.build and args.adapter != "memshare":
        parser.error("build labels are supported only by memshare")
    if args.background_rows < 0 or (args.background_rows and args.adapter != "memshare"):
        parser.error("background rows must be nonnegative and are supported only by memshare")
    if not 1 <= args.samples <= args.seed or args.seed < 2 * args.clients:
        parser.error("need 1 <= samples <= seed and at least two seed rows per client")
    os.environ.update(LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false", OTEL_SDK_DISABLED="true")
    asyncio.run(main(args))
