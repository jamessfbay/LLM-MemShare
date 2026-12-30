"""Development-only FinQA and SWE handoff. See docs/TRANSFER_HANDOFF.md."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys


SCHEMA = "memshare.transfer.v2"
ARMS = ("baseline", "lexical", "structure", "hybrid", "coverage")
BASE = {"op", "domain", "receipt"}
FIELDS = {"schema", "domain", "version", "receipts", "active", "revoked", "sha256"}


class HandoffError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise HandoffError(message)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate key")
    return obj


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def is_receipt(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def parse_request(raw):
    require(len(raw) <= 4096, "request too large")
    req = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(req, dict) and req.get("op") in ("publish", "read", "revoke"),
            "invalid operation")
    publish = req["op"] == "publish"
    require(req.keys() == (BASE | {"previous", "active"} if publish else BASE),
            "invalid fields")
    require(req["domain"] in ("finqa", "swe") and is_receipt(req["receipt"]),
            "invalid domain or receipt")
    if publish:
        require(req["active"] in ARMS, "invalid arm")
        require(req["previous"] is None or is_receipt(req["previous"]), "invalid previous")
    return req


def load(directory, name, domain):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and info.st_nlink == 1, "unsafe state")
        state = json.load(stream, object_pairs_hook=unique)
    require(isinstance(state, dict) and state.keys() == FIELDS, "invalid state")
    digest = state.pop("sha256")
    require(digest == hashlib.sha256(canonical(state)).hexdigest(), "state hash mismatch")
    history = state["receipts"]
    require(state["schema"] == SCHEMA and state["domain"] == domain
            and state["active"] in ARMS and type(state["revoked"]) is bool
            and isinstance(history, list) and history and all(map(is_receipt, history))
            and type(state["version"]) is int
            and state["version"] == len(history) == len(set(history)), "invalid state")
    return state


def save(directory, name, state):
    digest = hashlib.sha256(canonical(state)).hexdigest()
    data = canonical({**state, "sha256": digest})
    tmp = f".{name}.{secrets.token_hex(16)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        os.unlink(tmp, dir_fd=directory)
        raise
    os.fsync(directory)


def exchange(directory, req):
    domain, token, op = req["domain"], req["receipt"], req["op"]
    name = f"memshare-transfer-v2-{domain}.json"
    state = load(directory, name, domain)
    history = state["receipts"] if state else []
    current = history[-1] if history else None
    result = {"domain": domain, "receipt": token}
    if op == "revoke":
        require(token == current, "receipt mismatch")
        if not state["revoked"]:
            state["revoked"] = True
            save(directory, name, state)
        return {**result, "revoked": True}

    # Revocation takes precedence even over a retry after a lost response.
    require(not state or not state["revoked"], "domain revoked")
    if op == "read":
        require(token == current, "receipt mismatch")
    elif token == current:
        parent = history[-2] if len(history) > 1 else None
        require(req["previous"] == parent and req["active"] == state["active"],
                "conflicting retry")
    else:
        require(req["previous"] == current, "stale previous")
        require(token not in history, "replayed receipt")
        history.append(token)
        state = {"schema": SCHEMA, "domain": domain, "version": len(history),
                 "receipts": history, "active": req["active"], "revoked": False}
        save(directory, name, state)
    return {**result, "active": state["active"]}


def main():
    require(len(sys.argv) == 2 and sys.argv[1], "expected PRIVATE_DIR")
    require(os.getenv("NODE_ENV") != "production" and os.getenv("NOX_DEPLOY_LEARNING") != "1",
            "development only")
    req = parse_request(sys.stdin.buffer.read(4097))
    os.umask(0o077)
    directory = os.open(Path(sys.argv[1]), os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "expected private directory")
        # The directory inode stays stable across atomic state replacements.
        fcntl.flock(directory, fcntl.LOCK_EX)
        return exchange(directory, req)
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except (HandoffError, ValueError, OSError, RecursionError) as error:
        message = str(error) if isinstance(error, HandoffError) else "invalid input or storage"
        print(json.dumps({"error": message}))
        sys.exit(1)
