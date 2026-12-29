# Local memory storage benchmark

This experiment measures the time an application waits to create one record or fetch one known ID. It also checks what happens when a second reader requests the same record. Use it to estimate the cost of each integration path. A namespace lookup and an authenticated API request provide different guarantees.

For the newer filtered-page and batch experiments see [Retrieval benchmarks](RETRIEVAL_BENCHMARKS.md). The single-ID and quota measurements below predate migration 0008.

## Measured paths

| Project and version | Timed read and write | Untimed access check |
| --- | --- | --- |
| [LLM-MemShare 74de4ae](https://github.com/jamessfbay/LLM-MemShare/commit/74de4aee6280a8c45daa77a3c44328c2410d8a8c) | Loopback HTTP GET and POST under an agent credential. Includes JSON, permission checks, rate accounting and audit writes. Creates include an idempotency key and quota check. | A different tenant got 404. A second agent in the same workspace got 404, then read the exact record with a grant, then got 404 after revocation. |
| [LangMem 0.0.30](https://langchain-ai.github.io/langmem/reference/tools/) | The manage-memory tool creates a record. LangGraph PostgresStore 3.3.0 reads the key directly. One PostgreSQL connection per worker, vector indexing off. | A second connection found the key in the shared namespace and missed it in another namespace. |
| [Letta 0.16.8](https://pypi.org/project/letta/0.16.8/) | Python BlockManager creates and fetches core memory blocks using PostgreSQL. The fixture creates the five ORM tables needed for this path. It skips the HTTP server, agent loop and archival search. | A second actor in the same organization read the block. An actor in a different organization received no block. Actors are supplied to the manager directly. |
| [Mem0 2.2.1](https://github.com/mem0ai/mem0/blob/main/mem0/memory/main.py) | Python Memory.get and Memory.add with `infer=False`, local disk-backed Qdrant 1.21.0 and SQLite history. The supplied MockEmbeddings returns a fixed 10-element vector. No extraction, real embeddings, spaCy or BM25. A lock serializes writes to the shared embedded client. | The user-filtered list returned the record for user A and excluded it for B. The tested get-by-ID method takes only an ID. |
| [Graphiti 1.0.1](https://github.com/getzep/graphiti/blob/main/graphiti_core/driver/operations/episode_node_ops.py) | Direct episode-node save and get-by-UUID through local Relate 1.0.1. Excludes graph extraction, entity resolution and semantic search. | The same UUID resolved in its own group and raised NodeNotFoundError in another group. |
| [Hindsight 1.4.1](https://hindsight.ai/oss/developer/storage) | No timing. The local PostgreSQL 15.14 installation lacked pgvector. The bundled pg0 0.18.1 failed to initialize PostgreSQL 18.7 because the host had no free System V shared memory slots. | Untested. |

The probes above have different scope. A caller-selected filter, group or namespace test verifies partitioning. Only the MemShare path exercised distinct agent credentials, a grant and revocation through the server. The results establish no general security or feature ranking.

## Results

Each cell is the median of three independent trials. Latencies are milliseconds, throughput is completed operations per second and RSS is resident memory in MiB immediately after the write phase. The [raw JSON Lines](benchmarks/peer-storage.jsonl) include nanosecond samples, phase durations, versions, scope outcomes and verification counts.

| Adapter | Workers | Read p50 | Read p95 | Reads/s | Write p50 | Write p95 | Writes/s | RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| memshare | 1 | 0.933 | 1.212 | 1,011 | 1.424 | 1.687 | 688 | 42.6 + 10.2 |
| memshare | 4 | 1.301 | 2.587 | 2,111 | 3.303 | 4.142 | 1,150 | 42.7 + 10.7 |
| langmem | 1 | 0.455 | 0.805 | 1,973 | 0.558 | 1.207 | 1,445 | 93.4 |
| langmem | 4 | 0.476 | 0.673 | 7,949 | 1.188 | 2.039 | 3,040 | 94.6 |
| letta | 1 | 8.067 | 15.203 | 103 | 27.746 | 69.855 | 29 | 258.8 |
| letta | 4 | 8.458 | 14.664 | 428 | 13.851 | 18.138 | 279 | 266.1 |
| mem0 | 1 | 0.046 | 0.058 | 20,814 | 0.861 | 1.678 | 1,009 | 122.9 |
| mem0 | 4 | 0.135 | 0.200 | 26,815 | 3.956 | 7.601 | 934 | 126.5 |
| graphiti | 1 | 0.526 | 0.808 | 1,763 | 1.131 | 1.964 | 767 | 117.2 |
| graphiti | 4 | 2.101 | 2.747 | 1,837 | 4.731 | 5.872 | 817 | 117.3 |

RSS includes the Python driver and any in-process library or embedded store. MemShare presents the Python client and Rust server separately as client + server. PostgreSQL processes, OS caches and peak memory are excluded. RSS differs with the runtime and process boundary.

## Method

- Apple M1 Pro, 16 GB RAM, macOS, Python 3.11.14 and Rust 1.89 release build. MemShare, LangMem and Letta used separate temporary databases on the same local PostgreSQL 15.14 server. MemShare targets PostgreSQL 16+ for deployment.
- Each trial started a fresh process and store. It seeded 200 distinct 128-byte ASCII records, checked access on the first record and warmed up with two reads per worker. It timed 100 random point reads without replacement using seed 42, then 100 new writes. Every run checked all 300 IDs for uniqueness and read back every payload. A mismatch aborts the run.
- One or four closed-loop workers issued one operation at a time each. The driver uses asynchronous tasks, with thread dispatch for synchronous APIs. Latency includes adapter overhead and queueing. Throughput divides completed operations by wall time for the entire phase. The p95 uses the nearest rank. Startup, seeding, access probes and final verification are outside the timers.
- Trials ran sequentially on a shared development machine. Trial two reversed the adapter order. Short runs can be sensitive to scheduling and database caches. A separate 200-row pagination smoke test ran during the last Letta invocation. No external inference, retrieval-quality assessment, saturation testing, or recovery testing was performed.
- The [large-list experiment](../README.md#memory-list-performance) measures a different endpoint against an older MemShare build. Its speedups do not apply to these point reads or to other projects.

## Reproduce

Use a disposable local PostgreSQL control database with database and role creation privileges, `psql`, Python 3.11 and the Rust toolchain. Run from the repository root. The Letta Python service is pinned separately because newer `letta` distributions install a CLI. These commands pin the main packages used for the run. Transitive dependencies can vary.

```sh
export MEMSHARE_TEST_DATABASE_URL='postgresql://TEST_ADMIN:TEST_PASSWORD@127.0.0.1:5432/postgres'
bench_dir="$(mktemp -d)"
python3.11 -m venv "$bench_dir/peers"
python3.11 -m venv "$bench_dir/letta"
"$bench_dir/peers/bin/python" -m pip install psutil==7.2.2 orjson==3.13.0 \
  mem0ai==2.2.1 qdrant-client==1.21.0 graphiti-core==1.0.1 relate-db==1.0.1 \
  langmem==0.0.30 langgraph==1.3.6 langgraph-checkpoint-postgres==3.3.0 'psycopg[binary]==3.3.11'
"$bench_dir/letta/bin/python" -m pip install letta==0.16.8 asyncpg==0.32.0 \
  pgvector==0.5.1 pg8000==1.31.8 psutil==7.2.2 sqlalchemy==2.1.10
CARGO_PROFILE_RELEASE_STRIP=none cargo build --locked --release
```

Run the following in the same shell. Each invocation cleans up its own temporary store. Keep the raw output for comparison.

```sh
set -e
for trial in 1 2 3; do
  order="memshare langmem mem0 graphiti letta"
  if [ "$trial" = 2 ]; then order="letta graphiti mem0 langmem memshare"; fi
  for clients in 1 4; do
    for adapter in $order; do
      py="$bench_dir/peers/bin/python"
      if [ "$adapter" = letta ]; then py="$bench_dir/letta/bin/python"; fi
      "$py" scripts/benchmark-peers.py "$adapter" --clients "$clients" --trial "$trial"
    done
  done
done > "$bench_dir/samples.jsonl"
python3.11 scripts/summarize-peers.py "$bench_dir/samples.jsonl"
```

To verify the published table without installing the competitors, run `python3.11 scripts/summarize-peers.py docs/benchmarks/peer-storage.jsonl`. The checker recalculates each percentile and throughput from the recorded samples and elapsed times.

## MemShare quota and request paths

This second experiment compares [c813ec9](https://github.com/jamessfbay/LLM-MemShare/commit/c813ec92246224e245fab70e8fae8b3a022fe1d0) with the build that introduces [migration 0007](../migrations/0007_quota_usage.sql). Both use authenticated HTTP against local PostgreSQL. Each file records both binary hashes. The peer measurements above predate this experiment. No other service was measured on these large write fixtures.

The baseline locked the tenant limits row and counted live memories for every create. The new path compares two values on the locked row. PostgreSQL statement triggers update usage once per affected tenant. The unique idempotency index arbitrates concurrent requests. The read and success audit share a statement. Pooled connections idle for under one second skip a separate health probe. A socket closed during that interval can fail its next operation. The experiment measures all these changes together.

### Three trials per configuration

The [raw samples](benchmarks/quota-usage.jsonl) use the hardware, driver, verification, payload size and timing method described above. The driver first inserts the indicated background rows directly in the same tenant, outside timing, and runs `VACUUM ANALYZE` on the populated table. For these preloaded runs the quota equals the background count plus the 300 HTTP records. All runs seed 200 records through HTTP, read 100 of those IDs, write 100 more records and verify all 300 payloads. The driver checks tenant denial and grant revocation before timing. Each run uses a fresh database. The baseline ran first except in trial two.

| Build | Background rows | Clients | Read p50 ms | Read p95 ms | Reads/s | Write p50 ms | Write p95 ms | Writes/s | Client + server RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline | 0 | 1 | 0.815 | 1.122 | 1,155 | 1.403 | 1.816 | 694 | 42.3 + 10.2 |
| candidate | 0 | 1 | 0.707 | 0.920 | 1,359 | 1.085 | 1.480 | 874 | 42.6 + 10.2 |
| baseline | 0 | 4 | 1.293 | 2.568 | 2,242 | 3.162 | 4.108 | 1,206 | 42.3 + 10.8 |
| candidate | 0 | 4 | 1.230 | 2.223 | 2,352 | 2.554 | 3.811 | 1,500 | 42.5 + 10.8 |
| baseline | 100000 | 4 | 1.339 | 3.113 | 2,099 | 49.631 | 56.149 | 79 | 42.9 + 10.7 |
| candidate | 100000 | 4 | 1.121 | 2.215 | 2,407 | 2.415 | 3.539 | 1,518 | 42.7 + 10.8 |

### One million background rows

This [single paired run](benchmarks/quota-million.jsonl) used four clients, 40 HTTP seed records, 40 timed reads and 40 timed writes. Both builds verified 80 payloads. Write p50 improved by 104.5× using unrounded values. This shorter run provides an initial scaling check. It cannot establish sustained capacity, a cross-project advantage or a repeatable 1,000× result.

| Build | Background rows | Clients | Read p50 ms | Read p95 ms | Reads/s | Write p50 ms | Write p95 ms | Writes/s | Client + server RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline | 1000000 | 4 | 1.667 | 8.870 | 1,335 | 272.996 | 315.812 | 14 | 31.6 + 10.8 |
| candidate | 1000000 | 4 | 1.386 | 2.835 | 1,607 | 2.614 | 3.915 | 1,390 | 28.2 + 10.8 |

### Reproduce the paired runs

Set the local control URL as above. Use the current benchmark script for both binaries. The following commands build the baseline from an archive without changing the working tree.

```sh
set -eu
bench_dir="$(mktemp -d)"
mkdir "$bench_dir/old"
git archive c813ec9 | tar -x -C "$bench_dir/old"
export CARGO_PROFILE_RELEASE_STRIP=none
cargo build --release --locked --manifest-path "$bench_dir/old/Cargo.toml"
cargo build --release --locked
python3.11 -m venv "$bench_dir/env"
py="$bench_dir/env/bin/python"
"$py" -m pip install psutil==7.2.2
run_pair() {
  builds="baseline candidate"
  if [ "$1" = 2 ]; then builds="candidate baseline"; fi
  for build in $builds; do
    binary="$PWD/target/release/llm-memshare"
    if [ "$build" = baseline ]; then binary="$bench_dir/old/target/release/llm-memshare"; fi
    MEMSHARE_BENCH_BINARY="$binary" "$py" scripts/benchmark-peers.py memshare \
      --build "$build" --trial "$1" --clients "$2" --background-rows "$3" \
      --seed "$4" --samples "$5"
  done
}
for trial in 1 2 3; do
  run_pair "$trial" 1 0 200 100
  run_pair "$trial" 4 0 200 100
  run_pair "$trial" 4 100000 200 100
done > "$bench_dir/quota-usage.jsonl"
run_pair 1 4 1000000 40 40 > "$bench_dir/quota-million.jsonl"
"$py" scripts/summarize-peers.py "$bench_dir/quota-usage.jsonl"
"$py" scripts/summarize-peers.py "$bench_dir/quota-million.jsonl"
```

Use the files under `docs/benchmarks/` in the last two commands to check the published numbers without running a database.
