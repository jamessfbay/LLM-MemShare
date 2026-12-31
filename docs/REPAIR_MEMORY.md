# Development repair memory (phase 3)

Run `python3 -I tools/repair_memory.py PRIVATE_DIR` on local Unix with Python
3.11+. Use a fresh, existing, caller-owned 0700 directory under trusted
parents per proposal. The CLI refuses `NODE_ENV=production` and
`NOX_DEPLOY_LEARNING=1`. It never executes, applies or deploys repairs.

Send **one** UTF-8 JSON object per invocation (4096 bytes maximum):

```jsonl
{"op":"stage","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","proposal":{"strategy":"scaled_even","lesson":"Check dimensions after scaling.","guardrails":["Preserve unscaled dimensions."],"candidate_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}
{"op":"read","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
{"op":"revoke","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
```

Use caller-verified SHA-256 values (64 lowercase hex digits). The caller
verifies the Git paths, pinned revision and candidate, hashing raw files
as bytes. Send only prose and metadata, never source, patches or secrets.
The CLI rejects extra fields, duplicate keys, multiline text and triple
backticks; it cannot identify arbitrary source disguised as prose.
Use `scaled_even` or `always_even`; `unchanged` is a baseline only.
The lesson is 1-512 printable characters; supply 1-8 guardrails of 1-256
printable characters each. Blank notes are invalid.

- Stage and read return `{receipt,proposal,status:"proposed",production_authorized:false}`.
  Only identical stage retries succeed. Read and revoke require the same receipt.
- Revoke returns `{receipt,status:"revoked",production_authorized:false}`.
  It replaces the proposal with a persistent tombstone. Only matching
  revoke retries succeed afterward. Previously delivered copies are unaffected.
- Errors return one `{"error":"..."}` on stdout with nonzero exit status.

The CLI holds an exclusive directory `flock` through atomic replacement of
`memshare-repair-v1.json` (0600). Its SHA-256 covers the record without
`sha256`, encoded as `json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()`.
This detects corruption, not deletion, rollback or owner tampering.

Test: `python3 -I tests/test_repair_memory.py -v`.

## Offline review of derived strategies

Before disclosing a derived strategy, check its own grant and every direct
and transitive parent grant. Each strategy ID is a decision grant `case`.
Use a trusted, complete parent map (explicit `[]` for leaves) and independently
verified receipts, not receipts copied from the grants being checked.

From the repository root, with illustrative receipts and Unix seconds:

```python
from tools.strategy_grants import authorize_review

parents = {"candidate": ["revision"], "revision": ["base"], "base": []}
receipts = {"candidate": "a" * 64, "revision": "b" * 64, "base": "c" * 64}
grants = [
    dict(case=node, scope="review", receipt=digest, recipient="reviewer",
         expires_at=200, revoked=False)
    for node, digest in receipts.items()
]
assert authorize_review("candidate", parents, receipts, grants, "reviewer", now=100)
grants.append(dict(grants[-1], revoked=True, expires_at=90))
assert not authorize_review("candidate", parents, receipts, grants, "reviewer", now=100)
```

`authorize_review` calls `tools.decision_grant.allowed` for the exact case,
`review` scope, receipt and recipient. Expiry is exclusive. Any matching
revocation wins even after it expires. A malformed grant anywhere denies review.

For a different grant source, call `authorize(root, parents, allowed)` from
the same module. Supply a synchronous `allowed(node_id)` that checks current
access. Only literal `True` passes. Lookup exceptions, missing nodes, malformed
parent lists and reachable cycles deny access. Shared ancestors are checked
at most once per call. Unrelated branches need no grants.

Use a consistent snapshot and recheck with fresh data and time before each
disclosure. Neither helper authenticates callers, detects omitted edges,
recalls prior disclosures, nor authorizes execution or deployment. The
repair CLI does not invoke these helpers automatically.

Test: `python3 -m unittest discover -s tests -p 'test_*grant*.py' -v`.
