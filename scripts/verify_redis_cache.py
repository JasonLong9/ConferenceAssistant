"""Exercise the real Redis cache with an isolated server, SQLite and Chroma."""

import argparse
import json
import platform
import secrets
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_rag.chunks import build_chunks
from meeting_rag.search_cache import RedisSearchCache
from meeting_rag.service import RagService
from meeting_rag.vectors import ChromaIndex, HashEmbedding


class CountingIndex(ChromaIndex):
    calls = 0

    def search(self, *args):
        self.calls += 1
        return super().search(*args)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait_until(predicate, message, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise RuntimeError(message)


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def measure(search, repeats, index):
    before = index.calls
    samples = []
    for n in range(repeats):
        query = f"Project budget {n}"
        start = time.perf_counter_ns()
        rows = search(query)
        samples.append((time.perf_counter_ns() - start) / 1_000_000)
        require(bool(rows), "timed search returned no evidence")
    return {
        "median_ms": statistics.median(samples),
        "mean_ms": statistics.mean(samples),
        "samples_ms": samples,
        "vector_searches": index.calls - before,
    }


def verify(server, scratch, repeats):
    from redis.exceptions import ConnectionError, TimeoutError

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    password = secrets.token_hex(16)
    cache = RedisSearchCache.from_url(f"redis://:{password}@127.0.0.1:{port}/0", ttl_seconds=60)
    client = cache.client
    scratch.mkdir()
    config = scratch / "redis.conf"
    config.write_text(f'bind 127.0.0.1\nport {port}\nrequirepass {password}\n'
                      'save ""\nappendonly no\n', encoding="ascii")
    processes = []
    service = None

    def start_server():
        log_path = scratch / "redis.log"
        with log_path.open("wb") as log:
            process = subprocess.Popen([str(server), config.name], cwd=scratch,
                                       stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        processes.append(process)

        def ready():
            if process.poll() is not None:
                log_text = log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"Redis exited with code {process.returncode}: "
                                   f"{log_text.replace(password, '[redacted]')[-2000:]}")
            try:
                return client.ping()
            except (ConnectionError, TimeoutError):
                return False

        wait_until(ready, "Redis startup timed out")
        return process

    try:
        process = start_server()
        redis_version = client.info("server")["redis_version"]
        index = CountingIndex(scratch / "chroma", HashEmbedding())
        service = RagService(scratch / "chunks.sqlite3", index, search_cache=cache)
        service.ingest_chunks(build_chunks("a", "Planning", minutes="Project budget approved. " * 60))
        service.ingest_chunks(build_chunks("b", "Review", minutes="Project budget deferred."))

        def search(query="Budget decision", **scope):
            return service.search(query, top_k=3, **scope)

        first = search(meeting_id="a")
        old_key, = client.keys("*")
        old_value = json.loads(client.get(old_key))
        require(old_value == [[row["chunk_id"], row["score"]] for row in first],
                "Redis should store IDs and distances")
        ttl = client.ttl(old_key)
        require(0 < ttl <= 60, "Redis key missing configured TTL")
        require(search(meeting_id="a") == first and index.calls == 1, "repeat query missed Redis")

        service.ingest_chunks(build_chunks("a", "Planning", minutes="Revised budget approved."))
        updated = search(meeting_id="a")
        require(updated[0]["content"] == "Revised budget approved." and index.calls == 2
                and client.exists(old_key) == 1 and client.dbsize() == 2,
                "version replacement should create a new key without reusing the old entry")
        require(search(meeting_id="a") == updated and index.calls == 2, "updated entry missed Redis")

        for scope in ("a", "b", "a"):
            rows = search(allowed_meeting_ids={scope})
            require({row["meeting_id"] for row in rows} == {scope}, "authorization scope leaked")
        require(index.calls == 4, "authorized meeting sets did not partition cache hits")
        require({row["meeting_id"] for row in search()} == {"a", "b"}, "initial global result incomplete")
        service.delete_meeting("b")
        require({row["meeting_id"] for row in search()} == {"a"} and index.calls == 6,
                "global cache returned the deleted meeting")

        cache.ttl_seconds = 1
        try:
            keys_before = set(client.keys("*"))
            search("TTL probe")
            ttl_key, = set(client.keys("*")) - keys_before
            wait_until(lambda: not client.exists(ttl_key), "Redis key did not expire", seconds=5)
            before = index.calls
            search("TTL probe")
            require(index.calls == before + 1, "expired entry was not recalculated")
        finally:
            cache.ttl_seconds = 60

        def query(text):
            return search(text, meeting_id="a")

        for n in range(3):
            query(f"Warmup {n}")
            query(f"Warmup {n}")
        misses = measure(query, repeats, index)
        hits = measure(query, repeats, index)
        require(misses["vector_searches"] == repeats and hits["vector_searches"] == 0,
                "latency samples did not separate misses and hits")

        stop(process)
        before = index.calls
        require(search(meeting_id="a") == updated and search(meeting_id="a") == updated
                and index.calls == before + 2, "retrieval did not fall back after Redis stopped")
        start_server()
        # The application backs off for five seconds after a Redis error.
        time.sleep(5.1)
        before = index.calls
        require(search(meeting_id="a") == updated and search(meeting_id="a") == updated
                and index.calls == before + 1 and client.dbsize() == 1,
                "Redis cache did not recover after restart")

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "environment": {"python": platform.python_version(), "platform": platform.platform(),
                            "redis_server": redis_version, "redis_client": version("redis"),
                            "chroma": version("chromadb"), "sqlite": sqlite3.sqlite_version,
                            "embedding": HashEmbedding.identity},
            "checks": ["hit_skips_vector_search", "redis_value_and_ttl", "version_invalidation",
                       "authorized_scope_partition", "meeting_deletion", "ttl_expiration",
                       "outage_fallback", "restart_recovery"],
            "observed_initial_ttl_seconds": ttl,
            "latency": {"samples_per_group": repeats,
                        "scope": "RagService.search on warm local connections with synthetic data",
                        "miss": misses, "hit": hits},
        }
    finally:
        try:
            if service is not None:
                service.close()
        finally:
            try:
                cache.close()
            finally:
                for process in reversed(processes):
                    stop(process)
                config.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-server", required=True, type=Path, help="Path to a redis-server executable")
    parser.add_argument("--output", required=True, type=Path, help="New JSON report path")
    parser.add_argument("--repeats", type=int, default=40)
    args = parser.parse_args()
    if args.repeats < 1 or not args.redis_server.is_file() or args.output.exists():
        parser.error("provide an existing Redis executable, a new output path and positive repeats")
    # Keep the scratch directory under the workspace for restricted environments.
    tmp = Path(__file__).resolve().parents[1] / ".tmp"
    tmp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="redis-cache-", dir=tmp, ignore_cleanup_errors=True) as temp:
        report = verify(args.redis_server.resolve(), Path(temp) / "instance", args.repeats)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(f"Passed {len(report['checks'])} Redis checks; report: {args.output}")


if __name__ == "__main__":
    main()
