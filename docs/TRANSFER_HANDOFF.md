# Development transfer handoff (phase 2)

Run `python -I tools/transfer_handoff.py PRIVATE_DIR` with Python 3.11+ on a
local Unix filesystem. Use an existing directory owned by the caller (0700)
under trusted parents. The CLI rejects `NODE_ENV=production` and
`NOX_DEPLOY_LEARNING=1`. It does not contact the production service.

Send one UTF-8 JSON object (maximum 4096 bytes) on stdin per invocation:

```jsonl
{"op":"publish","domain":"finqa","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","previous":null,"active":"hybrid"}
{"op":"read","domain":"finqa","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
{"op":"revoke","domain":"finqa","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
```

- Domains: `finqa`, `swe`. Arms: `baseline`, `lexical`, `structure`, `hybrid`, `coverage`.
  No rows, labels, extra fields or duplicate keys are accepted.
- Use a caller-verified receipt (64 lowercase SHA-256 hex digits). Publish
  with `previous: null` initially, then the domain's current receipt. Use a
  fresh receipt for each change. Only the current publication can be retried,
  with exactly the same previous receipt and arm.
- Read and revoke require the current receipt. Revocation is idempotent and
  permanently blocks reads and publishes, including retries, for that domain
  in this directory. It cannot recall policies already delivered.
- Stdout is one JSON object: `{receipt,active,domain}` for publish/read,
  `{receipt,revoked:true,domain}` for revoke, or `{"error":"..."}` with
  nonzero exit status on failure.

The CLI locks the directory with advisory `flock`, syncs a temporary file,
atomically replaces `memshare-transfer-v2-<domain>.json` (0600), then syncs
the directory. Each domain retains only the current arm, receipt history
and versioning, revocation and integrity metadata. The SHA-256 covers the
state excluding `sha256` (sorted keys, compact separators, ASCII escapes).
It detects corruption, not owner tampering, deletion or rollback.

Test: `python3 -I tests/test_transfer_handoff.py -v`.
