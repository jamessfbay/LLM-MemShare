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
