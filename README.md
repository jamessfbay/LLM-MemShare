# LLM-MemShare

[![CI](https://github.com/jamessfbay/LLM-MemShare/actions/workflows/ci.yml/badge.svg)](https://github.com/jamessfbay/LLM-MemShare/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

Permissioned memory and task handoffs for agents, across model providers.

LLM-MemShare is open-source middleware written in Rust. Applications use one HTTP service to store shared context, control access, and pass versioned tasks between agents. A deployment can host multiple tenants; bearer credentials identify each tenant and principal, while PostgreSQL stores authorization and task state.

**Status: 0.2.0 beta.** The implemented API includes tenant administration, operational limits, credentials, grants, cursor-based memory access, leased agent handoffs, a Rust client, and narrow MCP/A2A adapters. Production security certification, recovery exercises, and remaining release gates are tracked in the [roadmap](docs/ROADMAP.md).

## Architecture at a glance

```text
Applications / agent orchestrators / Rust client
  |
  +-- Agent A: model/provider A -- function_call --+
  +-- Agent B: model/provider B -- tool_use -------+-- Authenticated HTTP
  +-- MCP or A2A client --------- JSON-RPC -------+
  +-- Any HTTP client ----------- native JSON ----+          |
                                                           v
  +------------------------------------------------------------+
  | LLM-MemShare: stateless Rust API processes                   |
  |                                                            |
  | Native routes / provider envelopes / MCP + A2A subsets      |
  |                         |                                  |
  | Credential lookup -> tenant + principal -> authorization   |
  |                         |                                  |
  | Administration | memories + grants | leased handoffs       |
  | Limits + rate checks | audit queries | process metrics      |
  |                         |                                  |
  | SQLx transactions, versions, idempotency, audit metadata    |
  +-------------------------+----------------------------------+
                            |
                            v
  +------------------------------------------------------------+
  | PostgreSQL: source of truth                                |
  | Tenants / principals / memberships / credentials / grants  |
  | Memories / history / handoffs / idempotency / audit events |
  | Composite tenant constraints + row-level security          |
  +------------------------------------------------------------+
```

External orchestrators run model calls and tool loops. MemShare stores the authorized context and task state they exchange. See the [detailed architecture](docs/ARCHITECTURE.md) for tenant relationships, request processing, state transitions, and horizontal deployment.

## What works today

| Capability | Implemented behavior |
| --- | --- |
| Multiple tenants | Operator provisioning, tenant-scoped identities, database row-level security. |
| Administration | Users, services, agents, tenant roles, workspaces, projects, memberships, lifecycle controls, tenant suspension, and cursor-based tenant-admin queries. |
| Credentials | Random bearer tokens, digest storage, expiration, revocation, rotation. |
| Permissioned memory | Private/workspace/project/agent scopes, explicit grants, CRUD, kind and substring filters, stable cursors, ordered batch reads, authorized version history, logical deletion. |
| Safe retries | Idempotency keys for creation; versions and row locks for mutations. |
| Agent handoffs | Inbox/outbox with cursors, create, claim, lease recovery, release, complete, cancel. |
| Cross-LLM exchange | Native JSON plus OpenAI-style and Anthropic-style envelopes for create, claim, and complete. |
| Rust client | In-crate asynchronous client for memory CRUD/list and native/provider-envelope handoff flows. |
| Protocol adapters | Authenticated MCP 2025-06-18 tools subset and A2A 0.2.6 message/task subset with a public Agent Card. |
| Operations | Tenant quotas, per-credential request limits, tamper-evident audit-chain queries, process-local metrics, embedded migrations, runtime-role checks, coverage, dependency audit, and release provenance. |

## Choosing a memory service

| Project | What it stores or manages | When to use it |
| --- | --- | --- |
| LLM-MemShare | Versioned records, explicit grants and leased tasks in PostgreSQL | Your application already runs the agents. You need to control which agent can read a record, claim a task or see its result. |
| [Mem0](https://github.com/mem0ai/mem0) | Memory associated with users, agents and runs | You want to extract and retrieve user preferences across sessions. |
| [Chroma](https://docs.trychroma.com/) | Documents, metadata and embeddings in collections | You want to retrieve documents by ID or run similarity searches. |
| [LangGraph PostgresStore](https://reference.langchain.com/python/langgraph/store/postgres/PostgresStore) | Namespaced records in PostgreSQL | You already run LangGraph and need persistent state across threads. |
| [LangMem](https://langchain-ai.github.io/langmem/reference/tools/) | Memory management tools with configurable LangGraph store namespaces | You already use LangGraph and want tools for agents to manage long-term memory. |
| [Graphiti](https://github.com/getzep/graphiti#readme) | A temporal knowledge graph with semantic, keyword and graph search | You need to trace changes in relationships or query facts as of a particular time. |
| [Hindsight](https://github.com/hindsightai/hindsight#readme) | Memory banks with retain, recall and reflect operations | You want to retrieve related experiences or generate a response from accumulated memories. |
| [Letta](https://github.com/letta-ai/letta#readme) | Stateful agents and their persistent memory | You want a platform that also manages the agent runtime. |

## Retrieving shared context

For the latest task updates, request `GET /v1/memories?kind=task_state&limit=10`. When a handoff supplies memory IDs, use [`POST /v1/memories/batch-read`](docs/API.md#retrieve-related-memories) to fetch up to 100 in one request. The service checks current access and returns visible records in the requested order. A batch generates one audit event. Use individual GETs when every memory must appear separately in the audit chain.

### Five-project comparison

How long does it take to load **100 known IDs from one million records**? With all IDs in its optional workspace cache, embedded MemShare had the lowest median latency of the six integrations for both changing and repeated batches. It still checked credentials, access, rate limits and the snapshot version in PostgreSQL and committed one audit event per batch.

| Integration and raw samples | Changing IDs (ms) | Same IDs (ms) | Changing / same latency vs. MemShare |
| --- | ---: | ---: | ---: |
| [MemShare, embedded Rust with preloaded content](docs/benchmarks/embedded-ten-million.jsonl) | 0.592 | 0.419 | 1.00× / 1.00× |
| [Mem0 2.2.1, 100 local get calls](docs/benchmarks/mem0-million.jsonl) | 0.984 | 0.737 | 1.66× / 1.76× |
| [Chroma 1.5.9, persistent collection](docs/benchmarks/chroma-million.jsonl) | 15.765 | 2.224 | 26.62× / 5.31× |
| [LangGraph PostgresStore 3.3.0, native batch](docs/benchmarks/retrieval-million.jsonl) | 4.293 | 2.785 | 7.25× / 6.65× |
| [Letta 0.16.8, core memory blocks](docs/benchmarks/letta-million.jsonl) | 19.679 | 12.428 | 33.22× / 29.69× |
| [Graphiti 1.0.1, embedded Relate 1.0.1](docs/benchmarks/episodes-million.jsonl) | 2,174.320 | 2,194.123 | 3,670.90× / 5,241.25× |

The last column divides each integration's median latency by MemShare's for each pattern. For example, changing IDs took 1.66× as long with Mem0. Only Graphiti with embedded Relate exceeded a 1,000× ratio. Mem0 used 100 serial calls against embedded Qdrant. The other paths used batch APIs. Direct Qdrant is a separate control in the next table.

These local runs used one worker, 128-byte payloads and the same seeded ID lists. Each cell reports the median of three trial p50s with three warm-ups and ten timed batches per pattern. We reran MemShare after optimization and used the archived results for the five other clients. Setup and preloading are excluded. Different backends, cache states and access policies affect latency. The results cover known-ID retrieval only.

For comparison, the [earlier full-record HTTP path](docs/RETRIEVAL_BENCHMARKS.md#million-row-follow-up) took **10.991 ms** for changing IDs and **1.332 ms** for repeated IDs without preloading. Mem0 was faster on both and LangGraph was faster on changing IDs. See the [method and reproduction steps](docs/RETRIEVAL_BENCHMARKS.md#five-project-comparison) or regenerate this table with `python3 scripts/summarize-retrieval.py --compare`.

### Compact reads over HTTP and in process

For read-mostly workspaces, use `POST /v1/memories/batch-read?view=content` or Rust `batch_read_content(&ids)` to fetch just the ID, kind and content. The [optional workspace cache](docs/OPERATIONS.md#optional-workspace-cache) requires migration 0009. It keeps content in memory and checks current access, request limits and the snapshot generation in PostgreSQL on each hit. Each successful batch commits one audit event.

| Client path | Changing IDs p50 / p95 ms | Same IDs p50 / p95 ms |
| --- | ---: | ---: |
| **MemShare Rust, embedded Axum** | **0.561 / 1.060** | **0.419 / 0.589** |
| MemShare Rust SDK, HTTP | 1.204 / 3.171 | 0.526 / 1.152 |
| MemShare Python, HTTP | 0.964 / 1.728 | 1.040 / 2.787 |
| Mem0 2.2.1, 100 local `Memory.get` calls | 0.979 / 1.237 | 0.722 / 0.898 |
| Direct embedded Qdrant, one batch | 1.011 / 2.001 | 0.354 / 0.454 |

The [embedded Rust example](examples/embedded_content.rs) had **43% lower median latency for changing IDs and 42% lower for repeated IDs** than the tested Mem0 path. Over HTTP the Rust SDK led on repeated-ID p50 only. Direct Qdrant had the fastest repeated batch. The HTTP server used about 386 MiB RSS at startup with this fixture.

This separate series used one worker, three trials and **100 timed calls** per pattern per trial. All MemShare requests hit the preloaded snapshot. Mem0 used embedded Qdrant. Each result was checked for ID, order, kind and content. These results cover known-ID reads and exclude cache misses, semantic retrieval and model calls. See [samples, methodology and reproduction steps](docs/RETRIEVAL_BENCHMARKS.md#compact-batch-comparison-with-mem0).

## Authenticated writes at scale

With **100,000 existing background memories** and four concurrent clients, median create latency fell from **49.63 ms to 2.42 ms** and throughput rose from **79 to 1,518 writes/s**. This historical test compares two MemShare builds on the same machine before the kind index in migration 0008. The service checks a locked usage counter instead of counting every live row for each create. Authentication, grants, idempotency, quota checks and audit writes remain enabled.

| Background rows | Clients | Read p50 (ms) | Write p50 (ms) | Write p95 (ms) | Writes/s |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 1 | 0.815 → 0.707 | 1.403 → 1.085 | 1.816 → 1.480 | 694 → 874 |
| 0 | 4 | 1.293 → 1.230 | 3.162 → 2.554 | 4.108 → 3.811 | 1,206 → 1,500 |
| 100,000 | 4 | 1.339 → 1.121 | 49.631 → 2.415 | 56.149 → 3.539 | 79 → 1,518 |

Values show the median of three trials per build, each with 200 additional seed records. The largest repeated workload improved write p50 by **20.5×** and throughput by **19.1×**. Server RSS was essentially unchanged. See the [measurements and reproduction steps](docs/BENCHMARKS.md#memshare-quota-and-request-paths) and [upgrade instructions](docs/OPERATIONS.md) before applying migration 0007.

A [single follow-up with one million background rows](docs/BENCHMARKS.md#one-million-background-rows) measured 273.00 → 2.61 ms write p50 with four clients. It used only 40 timed writes per build. These write comparisons cover two MemShare versions.

## Cross-project storage benchmark

How long does it take to fetch one known ID or save one new record? We ran five local integrations on the same Apple M1 Pro. Each started with 200 records of 128 bytes each. Four workers completed 100 reads followed by 100 writes per trial. The table shows the median of three trials. Every ID and payload was checked after each trial.

| Integration path | Read p50 (ms) | Write p50 (ms) | Reads/s | Writes/s |
| --- | ---: | ---: | ---: | ---: |
| LLM-MemShare 74de4ae HTTP with agent credentials and audit writes | 1.301 | 3.303 | 2,111 | 1,150 |
| LangMem tool writes and LangGraph PostgreSQL key reads | 0.476 | 1.188 | 7,949 | 3,040 |
| Letta 0.16.8 Python block manager with PostgreSQL | 8.458 | 13.851 | 428 | 279 |
| Mem0 with embedded Qdrant, fixed test vectors and serialized writes | 0.135 | 3.956 | 26,815 | 934 |
| Graphiti episode nodes with embedded Relate | 2.101 | 4.731 | 1,837 | 817 |

Mem0 had the lowest point-read latency here. LangMem with PostgreSQL had the highest write throughput. Only MemShare crossed an HTTP boundary and exercised agent credentials, grant revocation and per-request audit writes. The other paths used in-process APIs. Each path does different work, so these timings cannot rank complete services or predict semantic retrieval performance.

Hindsight could not start locally because the existing database lacked pgvector and its embedded PostgreSQL instance could not allocate shared memory. See the [full comparison](docs/BENCHMARKS.md) for one- and four-worker p95 latency, memory use, isolation checks, package versions and reproduction steps, or inspect the [raw samples](docs/benchmarks/peer-storage.jsonl).

## Memory list performance

This separate experiment compares **two versions of LLM-MemShare** on `GET /v1/memories` without a keyword filter. With **2 million visible records**, fetching the first 50 took about **2–3 ms** after optimization, down from **2.7–2.8 seconds**. Median speedup reached 1,303× in one run and 916× on repeat. The 1,000× target was not consistently met.

The [raw samples](docs/benchmarks/memory-list.jsonl) include the first page and the page reached with its cursor. Both builds returned identical JSON, including item order and the next cursor. Latencies show baseline → optimized. Speedup uses unrounded medians.

| Records | Page | p50 (ms) | p95 (ms) | p50 speedup |
| ---: | --- | ---: | ---: | ---: |
| 100,000 | First | 132.06 → 2.53 | 135.73 → 4.18 | 52× |
| 100,000 | Second | 132.62 → 2.76 | 149.28 → 3.23 | 48× |
| 1,000,000 | First | 1,376.01 → 2.29 | 1,442.02 → 2.64 | 602× |
| 1,000,000 | Second | 1,406.57 → 2.04 | 1,458.59 → 2.57 | 689× |
| 2,000,000 | First | 2,746.74 → 2.11 | 2,981.65 → 2.92 | 1,303× |
| 2,000,000 | Second | 2,862.17 → 2.24 | 3,154.16 → 2.63 | 1,277× |
| 2,000,000 (repeat) | First | 2,815.87 → 3.07 | 3,854.61 → 3.76 | 916× |
| 2,000,000 (repeat) | Second | 2,811.30 → 2.97 | 3,105.13 → 3.45 | 946× |

The baseline [a1a18cf](https://github.com/jamessfbay/LLM-MemShare/commit/a1a18cf14c03a991d7ce3b153760605094f82501) ran first. The candidate then applied [migration 0006](migrations/0006_read_paths.sql) to the same data. The new index follows the tenant-wide cursor order, so PostgreSQL can stop after finding 51 visible records. Empty searches skip text conversion. Handoff pages also batch reference checks into at most one SQL query per page, down from up to 200. That change is separate from the memory timings.

**Test conditions.** Apple M1 Pro, 16 GB RAM, Rust 1.89 release builds, local PostgreSQL 15.14, one HTTP keep-alive client and one database connection. Each page had three warm-ups and 20 timed reads per build. Timing includes authentication, rate accounting, access checks, audit writes and response transfer. The fixture uses one tenant and one workspace with all records visible. PostgreSQL 16+ remains the deployment target.

These are local runs on a shared development machine. An initial 100,000-row test measured 67× and 53×. The table uses the slower rerun with saved samples. Some baseline requests at 2 million rows overlapped with local test builds. The repeat ran separately with fresh data and no concurrent builds.

Selective permissions, expired records and keyword searches can require scanning many more rows. These results do not measure write performance, concurrent throughput or model latency. The new indexes consume disk space and add write overhead. Plan a maintenance window for migration 0006 on large tables because index creation can block writes.

### Reproduce the measurements

Use Python 3, `psql` and a disposable local PostgreSQL server with database and role creation privileges. Set `MEMSHARE_TEST_DATABASE_URL` to a local control database URL as in [API and verification](#api-and-verification). The [benchmark](scripts/benchmark-read.py) creates a temporary database and a non-owner runtime role, prints individual samples and removes both on exit.

```sh
bench_dir="$(mktemp -d)"
git archive a1a18cf | tar -x -C "$bench_dir"
export CARGO_PROFILE_RELEASE_STRIP=none
cargo build --release --locked --manifest-path "$bench_dir/Cargo.toml"
cargo build --release --locked
for rows in 100000 1000000 2000000 2000000; do
  python3 scripts/benchmark-read.py "$bench_dir/target/release/llm-memshare" \
    target/release/llm-memshare --rows "$rows" --samples 20
done
```

## Start locally

Requires Rust **1.89+** and PostgreSQL **16+**. The normal development path uses Cargo and a local PostgreSQL service. Follow the [complete setup guide](docs/GETTING_STARTED.md) to create the owner/runtime roles and database first.

```sh
git clone https://github.com/jamessfbay/LLM-MemShare.git
cd LLM-MemShare
cargo build --locked

# Set these to the connections created in the setup guide.
export MEMSHARE_OWNER_DATABASE_URL='postgresql://memshare_owner:OWNER_PASSWORD@127.0.0.1:5432/memshare'
export MEMSHARE_RUNTIME_DATABASE_URL='postgresql://memshare_runtime:RUNTIME_PASSWORD@127.0.0.1:5432/memshare'

MEMSHARE_DATABASE_URL="$MEMSHARE_OWNER_DATABASE_URL" cargo run --locked -- migrate

# Retain this secret: it becomes the first user's bearer credential.
export MEMSHARE_BOOTSTRAP_TOKEN="$(openssl rand -hex 32)"
MEMSHARE_DATABASE_URL="$MEMSHARE_OWNER_DATABASE_URL" \
  cargo run --locked -- bootstrap --tenant acme --workspace main --user alice

# Apply the runtime grants from the setup guide before serving.
MEMSHARE_DATABASE_URL="$MEMSHARE_RUNTIME_DATABASE_URL" cargo run --locked -- serve
```

Bootstrap prints `workspace_id` and `principal_id`. In another terminal, set those IDs and the retained bootstrap credential, then store a memory:

```sh
export MEMSHARE_TOKEN='<retained bootstrap token>'
export MEMSHARE_WORKSPACE_ID='<workspace_id>'
export MEMSHARE_PRINCIPAL_ID='<principal_id>'

curl --fail-with-body http://127.0.0.1:8080/v1/memories \
  -H "Authorization: Bearer $MEMSHARE_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: first-preference' \
  -d "{\"workspace_id\":\"$MEMSHARE_WORKSPACE_ID\",\"scope\":\"private\",\"scope_id\":\"$MEMSHARE_PRINCIPAL_ID\",\"kind\":\"preference\",\"content\":\"Prefers short reports\",\"source\":{}}"
```

The Cargo executable is `target/debug/llm-memshare` or `target/release/llm-memshare`. The optional container image installs it as `memshare`. The server defaults to `127.0.0.1:8080`; environment files are not loaded automatically.

## Cross-agent and cross-LLM handoffs

```text
Target owner grants Agent A permission to hand off to Agent B
                              |
Agent A + model A -- create --> queued task (version 1)
                              |
Agent B + model B -- inbox ---> discover task
                 -- claim ---> claimed task (version 2, bounded lease)
                 -- work ----> model/tool execution in B's orchestrator
                 -- complete > completed task (version 3, typed result)
                              |
Agent A ---------- read ------> consume result
```

Both agents belong to the same tenant workspace. Reading a handoff does not grant access to its referenced memories: each reference is reauthorized for the reader. OpenAI-style `function_call` and Anthropic-style `tool_use` mappings support the same create/claim/complete operations. These mappings are tested with deterministic fixtures; live provider inference and provider sessions remain the orchestrator's responsibility.

Use the [integration walkthrough](docs/INTEGRATIONS.md) for runnable HTTP examples and the [tool schemas](contracts/handoff-tools-v1.json) for model tool registration.

## API and verification

Public endpoints: `GET /health/live`, `GET /health/ready`, `GET /metrics`, `GET /.well-known/agent-card.json`, `GET /v1/openapi.json`, and `GET /v1/tool-contracts/handoff`. Resource, admin, MCP, and A2A routes use bearer authentication. The embedded OpenAPI document is a route inventory; [API documentation](docs/API.md) and the handoff tool schema provide request details.

```sh
cargo fmt --all -- --check
cargo clippy --all-targets --all-features -- -D warnings
cargo test --lib

# Use a dedicated local test server with database/role creation privileges.
MEMSHARE_TEST_DATABASE_URL='postgresql://TEST_ADMIN:TEST_PASSWORD@127.0.0.1:5432/postgres' \
  cargo test --all-targets --all-features
```

Integration tests create temporary databases and run requests through non-owner runtime roles. [Testing documentation](docs/TEST_PLAN.md) describes coverage and remaining gaps. `scripts/verify-multi-process.sh` starts three native processes against a disposable PostgreSQL database without Docker; the older Compose scenario remains optional.

## Documentation

Start with the [documentation index](docs/README.md), [setup guide](docs/GETTING_STARTED.md), [architecture](docs/ARCHITECTURE.md), [API](docs/API.md), [integrations](docs/INTEGRATIONS.md), and [operations](docs/OPERATIONS.md).

The current release does not include model inference, provider-session or private-reasoning transfer, full MCP/A2A conformance, semantic/vector retrieval, proposal approval, administrative hard deletion, or SDKs for languages other than Rust. See the [roadmap](docs/ROADMAP.md) and [implementation plan](docs/IMPLEMENTATION_PLAN.md).

Contributions follow [CONTRIBUTING.md](CONTRIBUTING.md), [governance](GOVERNANCE.md), the [code of conduct](CODE_OF_CONDUCT.md), and the [support policy](SUPPORT.md). Report vulnerabilities through [private vulnerability reporting](https://github.com/jamessfbay/LLM-MemShare/security/advisories/new), as described in the [security policy](.github/SECURITY.md). Licensed under [Apache-2.0](LICENSE).
