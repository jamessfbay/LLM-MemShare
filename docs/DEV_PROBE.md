# FinQA development policy handoff

Run `python3 -I tools/dev_probe_handoff.py PRIVATE_CAMPAIGN_DIR` with Python
3.11+ on a local Unix filesystem. Supply an existing, owner-only directory
(mode 0700) under trusted parents. Its basename is the NOX campaign name
(ASCII letters, digits and hyphens, with at least one letter or digit).
The CLI rejects `NODE_ENV=production` and `NOX_DEPLOY_LEARNING=1`.

Send **one** UTF-8 JSON object (up to 4096 bytes) per invocation. Example
requests for campaign `dev-1` (replace the illustrative receipt):

```jsonl
{"operation":"publish","campaign":"dev-1","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","policy":{"available_total":"adaptive","none":"adaptive","single":"adaptive","pair":"adaptive","dense_context":"adaptive","dense":"keep"},"previous":null}
{"operation":"read","campaign":"dev-1","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
{"operation":"revoke","campaign":"dev-1","receipt":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
```

- Publish only the worker's active routing map. All six keys are required;
  actions are `adaptive`, `keep`, `lead`, `total`, `lexical`, or `adjacent`.
  No labels, evidence, scores, extra fields or duplicate keys.
- Use the worker's ledger receipt (64 lowercase hex characters), not the
  policy hash. Set `previous` to null initially, then to the current handoff
  receipt. Exact current retries succeed without writing. A new publication
  requires a fresh receipt, including when rolling back to an earlier policy.
- Read and revoke require the current receipt. Revoke is idempotent and
  blocks all reads and publishes. To resume, an operator must stop the loop
  and select a fresh private campaign; retain the revoked directory.
- Success writes one JSON object to stdout: `{receipt,policy}` for publish/read
  or `{receipt,revoked:true}` for revoke. Failure writes `{"error":"..."}`
  and exits nonzero.

The CLI locks the campaign directory and atomically replaces
`memshare-dev-probe.json` (0600). It checks the schema, publication version
and SHA-256 of canonical state. Only the current policy and prior receipt
IDs are retained; file size and update cost grow with publication count.
The worker must verify its own ledger. This checksum detects corruption,
not forgery, deletion or restoration by the directory owner. Revocation
cannot recall already delivered policies. No network, production MemShare
API, credentials or deployment authority are involved.

Test: `python3 -I tests/test_dev_probe_handoff.py -v`.
