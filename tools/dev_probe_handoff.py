"""Local, development-only FinQA routing policy exchange. See docs/DEV_PROBE.md."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


STATE = Path("memshare-dev-probe.json")
SCHEMA = "memshare.dev-probe.v1"
SCOPES = {"available_total", "none", "single", "pair", "dense_context", "dense"}
ACTIONS = ("adaptive", "keep", "lead", "total", "lexical", "adjacent")
BASE = {"campaign", "receipt"}
PUBLISH = BASE | {"policy", "previous"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate key")
    return obj


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def receipt(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def check_policy(policy):
    require(isinstance(policy, dict) and policy.keys() == SCOPES
            and all(action in ACTIONS for action in policy.values()), "invalid policy")


def load(campaign):
    try:
        fd = os.open(STATE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and info.st_nlink == 1, "unsafe state")
        state = json.load(stream, object_pairs_hook=unique)
    require(isinstance(state, dict) and state.keys() == BASE | {
        "schema", "dev_only", "version", "prior", "policy", "revoked", "sha256"
    }, "invalid state")
    checksum = state.pop("sha256")
    require(checksum == hashlib.sha256(encode(state)).hexdigest(), "state hash mismatch")
    prior = state["prior"]
    require(state["schema"] == SCHEMA and state["dev_only"] is True
            and state["campaign"] == campaign and type(state["revoked"]) is bool
            and isinstance(prior, list) and all(map(receipt, prior))
            and len(set(prior)) == len(prior) and receipt(state["receipt"])
            and state["receipt"] not in prior and type(state["version"]) is int
            and state["version"] == len(prior) + 1, "invalid campaign or version")
    check_policy(state["policy"])
    return state


def save(state, directory):
    data = encode({**state, "sha256": hashlib.sha256(encode(state)).hexdigest()})
    with tempfile.NamedTemporaryFile(dir=".", delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(name, STATE)
            os.fsync(directory)
        finally:
            name.unlink(missing_ok=True)


def exchange(request, campaign, directory):
    require(isinstance(request, dict), "expected object")
    op = request.pop("operation", None)
    require(op in ("publish", "read", "revoke")
            and request.keys() == (PUBLISH if op == "publish" else BASE), "invalid request")
    token = request["receipt"]
    require(request["campaign"] == campaign and receipt(token), "invalid campaign or receipt")
    state = load(campaign)
    if op == "revoke":
        require(state and state["receipt"] == token, "receipt mismatch")
        if not state["revoked"]:
            state["revoked"] = True
            save(state, directory)
        return {"receipt": token, "revoked": True}

    require(not state or not state["revoked"], "campaign revoked")
    if op == "read":
        require(state and state["receipt"] == token, "receipt mismatch")
    else:
        check_policy(request["policy"])
        # Only the exact current publication can be retried after a lost response.
        if state and state["receipt"] == token:
            parent = state["prior"][-1] if state["prior"] else None
            require(request["previous"] == parent and request["policy"] == state["policy"],
                    "conflicting retry")
        else:
            require(request["previous"] == (state and state["receipt"]), "stale previous")
            prior = state["prior"] + [state["receipt"]] if state else []
            require(token not in prior, "reused receipt")
            state = {"schema": SCHEMA, "dev_only": True, "campaign": campaign,
                     "version": len(prior) + 1, "prior": prior, "receipt": token,
                     "policy": request["policy"], "revoked": False}
            save(state, directory)
    return {"receipt": token, "policy": state["policy"]}


def main():
    require(len(sys.argv) == 2, "expected PRIVATE_CAMPAIGN_DIR")
    require(os.getenv("NODE_ENV") != "production" and os.getenv("NOX_DEPLOY_LEARNING") != "1",
            "development only")
    path = Path(sys.argv[1])
    require(".." not in path.parts and path.name.isascii()
            and path.name.replace("-", "").isalnum(), "invalid campaign directory")
    raw = sys.stdin.buffer.read(4097)
    require(len(raw) <= 4096, "request too large")
    request = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    os.umask(0o077)
    directory = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "expected private campaign directory")
        # Lock the stable directory inode, not the file replaced on every update.
        fcntl.flock(directory, fcntl.LOCK_EX)
        os.fchdir(directory)
        return exchange(request, path.name, directory)
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except (ValueError, OSError, RecursionError) as error:
        print(json.dumps({"error": str(error) if type(error) is ValueError else "invalid input or storage"}))
        sys.exit(1)
