"""Compare two release binaries on one disposable local PostgreSQL database."""
import argparse
import contextlib
import http.client
import json
import math
import os
import secrets
import socket
import statistics
import subprocess
import time
from urllib.parse import unquote, urlsplit, urlunsplit


def sql(url, statement):
    parsed = urlsplit(url)
    env = {**os.environ, "PGHOST": parsed.hostname, "PGPORT": str(parsed.port or 5432),
           "PGDATABASE": unquote(parsed.path[1:])}
    if parsed.username:
        env["PGUSER"] = unquote(parsed.username)
    if parsed.password:
        env["PGPASSWORD"] = unquote(parsed.password)
    return subprocess.run(
        ["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1"], input=statement, text=True,
        stdout=subprocess.PIPE, check=True, env=env,
    ).stdout.strip()


@contextlib.contextmanager
def database():
    control = os.environ["MEMSHARE_TEST_DATABASE_URL"]
    url = urlsplit(control)
    if url.hostname not in ("localhost", "127.0.0.1", "::1") or url.query or url.fragment:
        raise ValueError("Use a local PostgreSQL control URL without query parameters")
    name = "memshare_bench_" + secrets.token_hex(8)
    role, password = name + "_reader", secrets.token_hex(24)
    created_role = False
    sql(control, f"CREATE DATABASE {name}")
    try:
        sql(control, f"CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'")
        created_role = True
        owner = url._replace(path="/" + name)
        host = url.netloc.rsplit("@", 1)[-1]
        runtime = owner._replace(netloc=f"{role}:{password}@{host}")
        yield urlunsplit(owner), urlunsplit(runtime), role
    finally:
        sql(control, f"DROP DATABASE {name} WITH (FORCE)")
        if created_role:
            sql(control, f"DROP ROLE {role}")


@contextlib.contextmanager
def serve(binary, runtime, *, connections=1, on_start=None, cache=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**os.environ, "MEMSHARE_DATABASE_URL": runtime, "RUST_LOG": "error",
           "MEMSHARE_BIND": f"127.0.0.1:{port}", "MEMSHARE_DATABASE_MAX_CONNECTIONS": str(connections)}
    for key in ("MEMSHARE_CACHE_TENANT", "MEMSHARE_CACHE_WORKSPACE", "MEMSHARE_CACHE_MIB"):
        env.pop(key, None)
    if cache:
        env.update(cache)
    with subprocess.Popen([binary, "serve"], env=env) as process:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        try:
            for _ in range(2400 if cache else 100):
                if process.poll() is not None:
                    raise RuntimeError("server exited")
                try:
                    conn.connect()
                    break
                except ConnectionRefusedError:
                    time.sleep(0.05)
            else:
                raise TimeoutError("server did not start")
            if on_start is not None:
                on_start(process.pid)
            yield conn
        finally:
            conn.close()
            process.terminate()


def measure(conn, path, token, samples, expected):
    times = []
    for i in range(samples + 3):
        start = time.perf_counter_ns()
        conn.request("GET", path, headers={"Authorization": "Bearer " + token})
        response = conn.getresponse()
        body = response.read()
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if response.status != 200:
            raise RuntimeError((response.status, body[:300]))
        page = json.loads(body)
        if len(page["items"]) != 50 or not page["next_cursor"]:
            raise RuntimeError("expected a full page and a cursor")
        if expected is None:
            expected = page
        if expected != page:
            raise RuntimeError("page contents, ordering or cursor changed")
        if i >= 3:
            times.append(elapsed)
    return expected, times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()
    if not 102 <= args.rows <= 100_000_000 or args.samples < 1:
        parser.error("need 102 to 100,000,000 rows and at least one measured request")
    token = secrets.token_hex(32)
    with database() as (owner, runtime, role):
        env = {**os.environ, "MEMSHARE_DATABASE_URL": owner, "MEMSHARE_BOOTSTRAP_TOKEN": token}
        subprocess.run([args.baseline, "migrate"], env=env, check=True)
        subprocess.run([args.baseline, "bootstrap", "--tenant", "bench", "--workspace",
                        "main", "--user", "owner"], env=env, check=True, stdout=subprocess.DEVNULL)
        print("PostgreSQL", sql(owner, "SHOW server_version"), vars(args), flush=True)
        sql(owner, f"""
            GRANT USAGE ON SCHEMA memshare TO {role};
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA memshare TO {role};
            GRANT EXECUTE ON FUNCTION memshare.authenticate_request(text) TO {role};
            SELECT set_config('memshare.tenant_id', id::text, false) FROM memshare.tenants;
            UPDATE memshare.tenant_limits SET max_memories = {args.rows};
            INSERT INTO memshare.memories
                (tenant_id,id,workspace_id,scope,scope_id,creator_principal_id,kind,content,updated_at)
            SELECT w.tenant_id,gen_random_uuid(),w.id,'workspace',w.id,p.id,'fact',
                   'Project update ' || n || ' ' || repeat('shared context ', 8),
                   now() - n * interval '1 second'
              FROM memshare.workspaces w JOIN memshare.principals p USING (tenant_id)
              CROSS JOIN generate_series(1,{args.rows}) AS n;
        """)
        sql(owner, "VACUUM ANALYZE memshare.memories")
        path = "/v1/memories?limit=50"
        pages, medians = {}, {}
        for label, binary in [("baseline", args.baseline), ("candidate", args.candidate)]:
            if label == "candidate":
                subprocess.run([binary, "migrate"], env=env, check=True)
            with serve(binary, runtime) as conn:
                for case in ("first", "next"):
                    route = path if case == "first" else path + "&cursor=" + pages["first"]["next_cursor"]
                    pages[case], times = measure(conn, route, token, args.samples, pages.get(case))
                    median = statistics.median(times)
                    p95 = sorted(times)[math.ceil(len(times) * 0.95) - 1]
                    medians.setdefault(case, median)
                    print(json.dumps(dict(build=label, page=case, p50_ms=median, p95_ms=p95,
                                          speedup=medians[case] / median, samples_ms=times)), flush=True)


if __name__ == "__main__":
    main()
