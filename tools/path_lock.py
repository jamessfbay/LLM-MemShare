"""Freeze a development campaign's selection before holdout; verify it read-only."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys


NAME = "path-lock.json"
HASHES = {"calibration_sha256", "panel_sha256", "components_sha256"}
LIMIT = 4096


def require(condition):
    if not condition:
        raise ValueError("invalid request or lock")


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def request():
    raw = sys.stdin.buffer.read(LIMIT + 1)
    require(len(raw) <= LIMIT)
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(obj, dict) and obj.keys() == HASHES | {"op", "candidate"})
    op = obj.pop("op")
    require(op in ("freeze", "verify"))
    require(obj["candidate"] in ("anchor", "rrf", "structure", "hybrid"))
    for key in HASHES:
        require(isinstance(obj[key], str) and re.fullmatch("[0-9a-f]{64}", obj[key]))
    return op, json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def publish(directory, data):
    tmp = f".{NAME}.{secrets.token_hex(16)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(fd, 0o400)
            os.fsync(fd)
        # Publish complete bytes only; link cannot replace an existing selection.
        os.link(tmp, NAME, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        os.unlink(tmp, dir_fd=directory)
    os.fsync(directory)


def check_lock(directory, op, data):
    try:
        fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        require(op == "freeze")
        publish(directory, data)
        return
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o400 and info.st_nlink == 1)
        require(stream.read(len(data) + 1) == data)


def main():
    require(len(sys.argv) == 2 and sys.argv[1])
    require(os.getenv("NODE_ENV", "").strip().lower() != "production"
            and os.getenv("NOX_DEPLOY_LEARNING", "").strip() != "1")
    op, data = request()
    directory = os.open(Path(sys.argv[1]), os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)
        fcntl.flock(directory, fcntl.LOCK_EX if op == "freeze" else fcntl.LOCK_SH)
        check_lock(directory, op, data)
    finally:
        os.close(directory)
    return {"locked": True, "production_authorized": False,
            "lock_sha256": hashlib.sha256(data).hexdigest()}


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except (ValueError, OSError, RecursionError):
        print('{"error":"invalid request, lock or development context"}')
        sys.exit(1)
