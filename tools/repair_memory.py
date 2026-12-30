"""Development-only repair proposals. See docs/REPAIR_MEMORY.md."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys


SCHEMA = "memshare.repair.v1"
NAME = "memshare-repair-v1.json"
REQUEST_LIMIT = 4096
# ASCII escaping can expand a UTF-8 request on disk.
STATE_LIMIT = 32768


def require(condition):
    if not condition:
        raise ValueError("invalid request or state")


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode()


def parse(raw, limit):
    require(len(raw) <= limit)
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(obj, dict))
    return obj


def check_hash(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))


def check_note(value, limit):
    require(isinstance(value, str) and 0 < len(value) <= limit
            and value.strip() and value.isprintable() and "```" not in value)


def check_proposal(proposal):
    require(isinstance(proposal, dict) and proposal.keys() == {
        "strategy", "lesson", "guardrails", "candidate_sha256",
    })
    require(proposal["strategy"] in ("scaled_even", "always_even"))
    check_hash(proposal["candidate_sha256"])
    check_note(proposal["lesson"], 512)
    rules = proposal["guardrails"]
    require(isinstance(rules, list) and 1 <= len(rules) <= 8)
    for rule in rules:
        check_note(rule, 256)


def request(raw):
    obj = parse(raw, REQUEST_LIMIT)
    require(obj.get("op") in ("stage", "read", "revoke"))
    fields = {"op", "receipt"}
    if obj["op"] == "stage":
        fields.add("proposal")
    require(obj.keys() == fields)
    check_hash(obj["receipt"])
    if "proposal" in obj:
        check_proposal(obj["proposal"])
    return obj


def load(directory):
    try:
        fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and info.st_nlink == 1)
        state = parse(stream.read(STATE_LIMIT + 1), STATE_LIMIT)
    digest = state.pop("sha256", None)
    require(digest == hashlib.sha256(canonical(state)).hexdigest())
    require(state.get("schema") == SCHEMA and state.get("status") in ("proposed", "revoked"))
    fields = {"schema", "receipt", "status"}
    if state["status"] == "proposed":
        fields.add("proposal")
    require(state.keys() == fields)
    check_hash(state["receipt"])
    if "proposal" in state:
        check_proposal(state["proposal"])
    return state


def save(directory, state):
    digest = hashlib.sha256(canonical(state)).hexdigest()
    data = canonical({**state, "sha256": digest})
    tmp = f".{NAME}.{secrets.token_hex(16)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        os.replace(tmp, NAME, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        os.unlink(tmp, dir_fd=directory)
        raise
    os.fsync(directory)


def exchange(directory, req):
    state = load(directory)
    op, receipt = req["op"], req["receipt"]
    if state is None:
        require(op == "stage")
        state = {"schema": SCHEMA, "receipt": receipt, "status": "proposed",
                 "proposal": req["proposal"]}
        save(directory, state)
    else:
        require(state["receipt"] == receipt)
        if op == "revoke":
            if state["status"] != "revoked":
                state = {"schema": SCHEMA, "receipt": receipt, "status": "revoked"}
                save(directory, state)
        else:
            require(state["status"] == "proposed")
            require(op != "stage" or req["proposal"] == state["proposal"])

    result = {"receipt": receipt, "status": state["status"], "production_authorized": False}
    if state["status"] == "proposed":
        result["proposal"] = state["proposal"]
    return result


def main():
    require(len(sys.argv) == 2 and sys.argv[1])
    require(os.getenv("NODE_ENV", "").strip().lower() != "production"
            and os.getenv("NOX_DEPLOY_LEARNING", "").strip() != "1")
    req = request(sys.stdin.buffer.read(REQUEST_LIMIT + 1))
    os.umask(0o077)
    directory = os.open(Path(sys.argv[1]), os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)
        # Lock the stable directory inode, not the file replaced on each write.
        fcntl.flock(directory, fcntl.LOCK_EX)
        return exchange(directory, req)
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        print(canonical(main()).decode())
    except (ValueError, OSError, RecursionError):
        print('{"error":"invalid request, storage or development context"}')
        sys.exit(1)
