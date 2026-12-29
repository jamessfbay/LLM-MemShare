# Retrieval benchmarks

These experiments answer two questions for an agent resuming work. How long does it take to load the ten latest task states? How long does it take to resolve a handoff containing 100 known IDs?

## Query design

The [LangGraph search API](https://reference.langchain.com/python/langgraph.store/base/BaseStore/search) supports exact metadata filters. The [PostgreSQL implementation](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/store/postgres/base.py) orders non-vector results by update time. The test uses `PostgresStore.search` with a kind filter and disables TTL refresh. A separate control adds a B-tree on `((value->'kind'), updated_at DESC)` and reconnects to the same store. This control is specific to the single namespace in the fixture.

MemShare [migration 0008](../migrations/0008_memory_kind_pages.sql) indexes tenant, kind, update time and ID for undeleted records. PostgreSQL can use an [ordered index with LIMIT](https://www.postgresql.org/docs/16/indexes-ordering.html) to stop after enough authorized matches. In a separate million-row generic-plan check, the index returned 11 rows for a page of 10 and a cursor check. Expired or inaccessible rows and additional substring filters can require more work. The MemShare index used 119.3 MiB at one million rows. The LangGraph [expression index](https://www.postgresql.org/docs/16/indexes-expressional.html) used 40.5 MiB. Both incur write and storage overhead.

For batch reads the other clients use [LangGraph batch](https://reference.langchain.com/python/langgraph.store/base/BaseStore/batch) with 100 GetOps and [Graphiti episode operations](https://github.com/getzep/graphiti/blob/main/graphiti_core/driver/operations/episode_node_ops.py) with `get_by_uuids`. Graphiti uses embedded Relate and its built-in index setup. The driver restores input order for Graphiti before stopping the timer. The MemShare path uses one authenticated HTTP request with RLS, one rate-limit unit and one aggregate audit event. The other clients run in process. Their access and audit policies differ. The serial MemShare control performs 100 authenticated GETs and records 100 individual audit events.

## Method

The host was an Apple M1 Pro with 16 GB of RAM, macOS, Python 3.11, Rust 1.89 release mode and local PostgreSQL 15.14. MemShare targets PostgreSQL 16+ for deployment. Each trial used one worker and fresh stores. The PostgreSQL pair used separate tables on the same database, with MemShare first in trials one and three. The default LangGraph search ran before the added index. Graphiti ran separately.

The fixture uses one workspace, namespace or group. Every fifth record is a task state and all others are facts. Each record has 128 bytes of ASCII content. Unique timestamps determine the expected page order. Batch IDs come from the same seeded random sequence for each project. Every request checks ID, kind, content and order. Timers include the client call and result conversion. Setup, direct data loading, index creation and assertions are outside timing. Each operation has three warm-ups and ten timed calls per trial. Reported p50 and p95 are medians of three trial statistics. With only ten samples the nearest-rank p95 is the maximum in each trial.

The random batch changes its 100 IDs between calls. The serial control reuses those IDs after the batch phase, so cache state may favor serial reads. The repeated batch always requests the same 100 IDs. No cache is flushed or guaranteed cold. Results exclude semantic retrieval, inference, graph construction, saturation, and multi-tenant contention. Data layout, index design, caches, serialization and hardware can change the ratios.

## Five-project comparison

Run `python3 scripts/summarize-retrieval.py --compare` from the checkout to regenerate the [README table](../README.md#five-project-comparison). The script checks each trial's sample counts, consistency, p50 and p95, then divides the median of the three trial p50s by the corresponding unrounded MemShare value. The two ratios refer to changing and repeated ID lists respectively.

All six integrations use the same logical fixture, seeded ID lists and sample counts. The [embedded Rust samples](benchmarks/embedded-ten-million.jsonl) were collected separately after the optimization. The five comparison series come from the [additional storage paths](#additional-storage-paths) and [million-row follow-up](#million-row-follow-up). All clients run in process, with PostgreSQL connections where required. Mem0 uses 100 serial lookups. The others accept a batch. The MemShare snapshot contains all requested IDs and every batch performs authorization and auditing. Cache population, index builds and fixture setup are excluded.

For a fresh MemShare run, use the local PostgreSQL settings and Python environment from the compact comparison below. The [other adapters](#reproduce-the-additional-paths) and [LangGraph and Graphiti drivers](#reproduce) default to the same ten samples. Keep these trials separate from the 100-sample series.

```sh
set -eu
out="$(mktemp -d)"
CARGO_PROFILE_RELEASE_STRIP=none cargo build --release --locked
CARGO_PROFILE_RELEASE_STRIP=none cargo build --release --locked --example embedded_content
for trial in 1 2 3; do
  python3 scripts/benchmark-blocks.py memshare --embedded --rows 1000000 \
    --samples 10 --trial "$trial" >> "$out/embedded-ten-million.jsonl"
done
python3 scripts/summarize-retrieval.py "$out/embedded-ten-million.jsonl"
```

## Compact batch comparison with Mem0

The table shows milliseconds per 100 records as p50 / p95. Each integration links to its nanosecond samples.

| Client and transport | Changing IDs | Same IDs |
| --- | ---: | ---: |
| [MemShare embedded Axum](benchmarks/embedded-content-million.jsonl) | 0.561 / 1.060 | 0.419 / 0.589 |
| [MemShare Rust SDK over HTTP](benchmarks/sdk-content-million.jsonl) | 1.204 / 3.171 | 0.526 / 1.152 |
| [MemShare Python HTTP](benchmarks/content-million.jsonl) | 0.964 / 1.728 | 1.040 / 2.787 |
| [MemShare Python HTTP after the SDK run](benchmarks/sdk-content-million.jsonl) | 0.954 / 2.862 | 1.052 / 4.173 |
| [Mem0 2.2.1 with embedded Qdrant](benchmarks/mem0-content-million.jsonl) | 0.979 / 1.237 | 0.722 / 0.898 |
| [Direct Qdrant 1.21.0 batch control](benchmarks/mem0-content-million.jsonl) | 1.011 / 2.001 | 0.354 / 0.454 |

The embedded Rust path had lower median latency than Mem0 in all three trials for both access patterns. The ratio of median latencies was 1.74× for changing IDs and 1.72× for repeated IDs. The embedded p50 ranges were 0.557–0.606 ms and 0.365–0.430 ms respectively. The changing-ID p95 ranged from 0.871 to 1.473 ms.

The Rust HTTP client had a 27% lower median than Mem0 for repeated batches. Its changing-ID median and both p95s were higher. The Python HTTP client's changing-ID median was within 2% of Mem0 in the Python-only run. Treat that small difference as inconclusive. Python HTTP repeated reads were slower than Mem0. The direct Qdrant control had the lowest repeated-ID median.

The earlier full HTTP response took 10.991 ms for changing IDs. The compact Python HTTP response took 0.964 ms, a ratio of 11.4×. That comparison includes a smaller response, preloading and a different sample count. It cannot isolate any one change. The HTTP processes used about 386 MiB RSS at readiness, excluding PostgreSQL and the client. Launch through first connection took about 0.87 seconds on the prebuilt database. An initial development run that overlapped a build is excluded from the three release trials.

The [embedded driver](../examples/embedded_content.rs), [Rust SDK driver](../examples/benchmark_content.rs) and [Python harness](../scripts/benchmark-blocks.py) use the same seeded 100-ID lists on one million workspace records with 128-byte content. Each path runs three trials on the host described above. Each trial takes three warm-ups and **100 timed calls per phase**. P50 and nearest-rank p95 are calculated within each trial and summarized by their medians. The comparison uses a single worker. Every call checks IDs, kind, content and order outside the timer.

MemShare uses one JSON request with a bearer credential, PostgreSQL authorization, rate accounting and a committed aggregate audit. The [optional cache](OPERATIONS.md#optional-workspace-cache) is sized at 384 MiB. All requested IDs fit. The embedded variant invokes the Axum router using Tower in the Rust process. Its timer includes JSON request encoding, all middleware, the PostgreSQL round trip, response assembly and decoding. The Python-only series starts immediately after setup. A separate series waits five seconds after preload, runs the Rust client and then repeats the Python test on the same process. The SDK times request encoding, loopback HTTP and decoding into typed records. Python includes JSON conversion and normalization into tuples. Each series checks the process hit counter and database audit count including warm-ups.

Mem0 uses 100 serial Python `Memory.get` calls with embedded Qdrant. The direct Qdrant control runs first on the same collection and retrieves 100 records in a single call. These paths have different languages, transport, access checks and return types. The results exclude setup, cache misses, concurrent writes, extraction, semantic recall and model calls.

### Reproduce the compact comparison

Use a local disposable PostgreSQL control URL with database and role creation privileges. The scripts create and drop isolated databases and roles.

```sh
set -eu
: "${MEMSHARE_TEST_DATABASE_URL:?set a local control URL}"
out="$(mktemp -d)"
python3.11 -m venv "$out/venv"
py="$out/venv/bin/python"
"$py" -m pip install psutil==7.2.2 mem0ai==2.2.1 qdrant-client==1.21.0 orjson==3.13.0
CARGO_PROFILE_RELEASE_STRIP=none cargo build --release --locked
CARGO_PROFILE_RELEASE_STRIP=none cargo build --release --locked --example benchmark_content --example embedded_content
for adapter in mem0 memshare sdk embedded; do
  for trial in 1 2 3; do
    set -- "$adapter"
    if [ "$adapter" = sdk ]; then set -- memshare --sdk --settle 5; fi
    if [ "$adapter" = embedded ]; then set -- memshare --embedded; fi
    "$py" scripts/benchmark-blocks.py "$@" --rows 1000000 --trial "$trial" --samples 100 \
      >> "$out/$adapter.jsonl"
  done
done
"$py" scripts/summarize-retrieval.py "$out"/*.jsonl
```

## Million-row follow-up

The [PostgreSQL samples](benchmarks/retrieval-million.jsonl) and [Graphiti samples](benchmarks/episodes-million.jsonl) include random and repeated requests on the same logical fixture. The repeated phase uses the first warm-up batch and runs after changing-ID requests. Each trial starts fresh. There is no application-level result cache. PostgreSQL and the OS can keep repeatedly accessed pages in memory. The tests used LangGraph 1.3.6 with langgraph-checkpoint-postgres 3.3.0 and psycopg 3.3.11, and Graphiti 1.0.1 with Relate 1.0.1.

| Operation | MemShare p50 / p95 ms | LangGraph p50 / p95 ms | Graphiti p50 / p95 ms |
| --- | ---: | ---: | ---: |
| Same 100 IDs | 1.332 / 1.632 | 2.785 / 3.794 | 2,194.123 / 2,660.042 |
| Changing 100 IDs | 10.991 / 16.081 | 4.293 / 6.804 | 2,174.320 / 2,363.284 |
| Latest 10 task states | 2.034 / 2.596 | 124.235 / 143.130 default | Untested |
| Latest 10 task states with optional LangGraph index | — | 0.205 / 0.299 | — |
| 100 serial HTTP GETs | 71.099 / 85.962 | — | — |

The repeated-ID Graphiti-to-MemShare latency ratios were 1,590×, 1,503× and 1,713× in paired trials. Dividing the two median p50s gives 1,647× using unrounded samples. This comparison applies only to these operations and backends. Random batches gave a 198× ratio against Graphiti. LangGraph was 2.56× faster than MemShare on those batches. For the latest task states, MemShare was 61× faster than default LangGraph. The indexed LangGraph control was 9.9× faster than MemShare. A different graph database, cache state, workload or access policy can change these outcomes.

Graphiti's native group-scoped batch is measured after its built-in index setup. Its driver receives all 100 IDs at once. No loop of single-record graph calls is used. Both list and batch results include the cost of reading content. No claim is made for the speed of a complete agent, an LLM call or accuracy. During setup of the second million-row PostgreSQL fixture, local multi-process and build checks ran on the same host.

## Additional storage paths

All latencies below are milliseconds per 100 records, including normalization into request order. The table uses the median of each trial statistic. The Qdrant control reads the same collection as Mem0 and is excluded from the five-project count.

| Integration and samples | Same IDs p50 / p95 | Changing IDs p50 / p95 |
| --- | ---: | ---: |
| [MemShare HTTP](benchmarks/retrieval-million.jsonl) | 1.332 / 1.632 | 10.991 / 16.081 |
| [Mem0, 100 serial calls](benchmarks/mem0-million.jsonl) | 0.737 / 0.989 | 0.984 / 1.183 |
| [Qdrant direct batch control](benchmarks/mem0-million.jsonl) | 0.355 / 0.389 | 1.191 / 1.705 |
| [Chroma 1.5.9](benchmarks/chroma-million.jsonl) | 2.224 / 2.702 | 15.765 / 21.970 |
| [LangGraph PostgresStore](benchmarks/retrieval-million.jsonl) | 2.785 / 3.794 | 4.293 / 6.804 |
| [Letta core blocks](benchmarks/letta-million.jsonl) | 12.428 / 14.144 | 19.679 / 32.320 |
| [Graphiti Relate](benchmarks/episodes-million.jsonl) | 2,194.123 / 2,660.042 | 2,174.320 / 2,363.284 |

Chroma's three changing-ID medians were 19.233, 15.765 and 7.867 ms. Letta's were 14.108, 19.679 and 30.223 ms. Both ranges illustrate the variability of these short local runs. Only MemShare crosses an HTTP boundary here. These figures cannot establish a ranking of full services or the cost of running identical authentication policies.

The follow-up uses the same 100 logical IDs, 128-byte payloads, three trials, random seeds and verification rules as the million-row run above. Each new adapter uses its own temporary directory or database. These runs took place later on the same machine. Some fixture preparation for Chroma overlapped with Letta and Mem0 runs. Treat small differences as inconclusive.

- [Letta 0.16.8](https://pypi.org/project/letta/0.16.8/) reads core memory blocks with `BlockManager.get_all_blocks_by_ids_async` under an organization actor. SQLAlchemy inserts the fixture outside timing. The adapter converts the required block ID prefix in the timed call.
- [Mem0 2.2.1](https://pypi.org/project/mem0ai/2.2.1/) uses 100 consecutive `Memory.get` calls. Qdrant Client 1.21.0 loads the local collection into memory. The fixture writes generated points in the pinned client's local SQLite format and reopens the store through Mem0. No third-party database files are loaded. The [Qdrant](https://qdrant.tech/documentation/manage-data/points/) control calls `retrieve` once with 100 IDs and runs before the Mem0 phase, so Mem0 can benefit from warm data. Both paths use one user and no per-call bearer authentication.
- [Chroma](https://docs.trychroma.com/docs/querying-collections/query-and-get) uses a persistent local collection and one `get(ids=...)` call with documents and metadata. The client restores the requested order. Chroma and Qdrant use fixed ten-dimensional vectors, excluded from read responses. The workload measures ID lookup only.
- [LangMem](https://langchain-ai.github.io/langmem/reference/tools/) delegates storage to a LangGraph store. The table measures the native PostgresStore path directly. No LangMem tool invocation is counted in the batch timing.
- [Hindsight](https://hindsight.ai/oss/developer/storage) has no timing here. On retest the local PostgreSQL 15.14 installation had no pgvector extension, and embedded PostgreSQL 18.7 failed at shared memory allocation. The host had all 32 System V shared memory slots allocated. No running database or host setting was changed.

### Reproduce the additional paths

Use Python 3.11 and the same disposable PostgreSQL control URL as below. The fixture loader is tied to the pinned local Qdrant version. Use separate environments to avoid dependency conflicts. Each run verifies the returned IDs, kind, order and payload for both changing and repeated inputs.

```sh
set -eu
out="$(mktemp -d)"
for adapter in letta mem0 chroma; do
  python3.11 -m venv "$out/$adapter"
  "$out/$adapter/bin/python" -m pip install psutil==7.2.2
done
"$out/letta/bin/python" -m pip install letta==0.16.8 asyncpg==0.32.0 \
  pgvector==0.5.1 pg8000==1.31.8 sqlalchemy==2.1.10
"$out/mem0/bin/python" -m pip install mem0ai==2.2.1 qdrant-client==1.21.0 orjson==3.13.0
"$out/chroma/bin/python" -m pip install chromadb==1.5.9
for trial in 1 2 3; do
  for adapter in letta mem0 chroma; do
    "$out/$adapter/bin/python" scripts/benchmark-blocks.py "$adapter" \
      --rows 1000000 --trial "$trial" >> "$out/$adapter.jsonl"
  done
done
python3.11 scripts/summarize-retrieval.py "$out"/*.jsonl
```

## Initial trials

The initial [PostgreSQL samples](benchmarks/retrieval.jsonl) and [Graphiti samples](benchmarks/episodes.jsonl) use changing IDs. MemShare uses a local HTTP client with a workspace user. LangGraph uses the native Python store. Graphiti uses a single episode group. No TTL refresh, embeddings, matching by meaning or model calls are involved. These are measurements of specific integration paths. The surrounding services provide different features.

| Rows | Operation | p50 ms | p95 ms |
| ---: | --- | ---: | ---: |
| 100,000 | MemShare recent | 2.232 | 4.474 |
| 100,000 | LangGraph default recent | 15.638 | 26.450 |
| 100,000 | LangGraph indexed recent | 0.366 | 0.749 |
| 100,000 | MemShare batch | 2.376 | 4.297 |
| 100,000 | MemShare serial | 69.493 | 81.857 |
| 100,000 | LangGraph batch | 2.498 | 3.944 |
| 100,000 | Graphiti batch | 201.077 | 218.477 |
| 1,000,000 | MemShare recent | 1.808 | 4.100 |
| 1,000,000 | LangGraph default recent | 118.112 | 122.536 |
| 1,000,000 | LangGraph indexed recent | 0.205 | 0.360 |
| 1,000,000 | MemShare batch | 19.614 | 31.459 |
| 1,000,000 | MemShare serial | 77.355 | 103.709 |
| 1,000,000 | LangGraph batch | 4.475 | 7.030 |

At one million rows the recent-page latency ratio against the default LangGraph schema was 65.3×. Adding the kind index reversed the result. Indexed LangGraph was 8.8× faster. For random batches at this size LangGraph took about a quarter of the time of MemShare. These observations are sensitive to PostgreSQL and OS caching. The sequential control reuses the IDs that the batch just loaded.

## Reproduce

From the project root, set `MEMSHARE_TEST_DATABASE_URL` to a disposable local PostgreSQL control database as in the [storage benchmark](BENCHMARKS.md#reproduce). The control account must be able to create roles and databases. Install a local `psql` and Python 3.11. Budget disk and memory for separate million-row stores. Every command opens and cleans up its own temporary store.

```sh
set -eu
out="$(mktemp -d)"
python3.11 -m venv "$out/env"
py="$out/env/bin/python"
"$py" -m pip install langgraph==1.3.6 langgraph-checkpoint-postgres==3.3.0 \
  'psycopg[binary]==3.3.11' graphiti-core==1.0.1 relate-db==1.0.1
CARGO_PROFILE_RELEASE_STRIP=none cargo build --release --locked
for trial in 1 2 3; do
  for rows in 100000 1000000; do
    "$py" scripts/benchmark-retrieval.py --rows "$rows" --trial "$trial" >> "$out/store.jsonl"
    "$py" scripts/benchmark-episodes.py --rows "$rows" --trial "$trial" >> "$out/graph.jsonl"
  done
done
"$py" scripts/summarize-retrieval.py "$out/store.jsonl"
"$py" scripts/summarize-retrieval.py "$out/graph.jsonl"
```

The initial runs predate the extra repeat phase. The scripts now report it alongside the changing-ID workload. To check archived results without starting any service, pass each JSONL file to `python3 scripts/summarize-retrieval.py`.
