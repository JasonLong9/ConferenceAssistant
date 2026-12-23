"""Optional Redis cache for ranked chunk IDs and their vector distances."""

import json
import logging
import math
import time

from .chunks import digest
from .observability import record_redis_cache

logger = logging.getLogger(__name__)


class RedisSearchCache:
    def __init__(self, client, *, ttl_seconds=300, connection_errors=(OSError,)):
        if type(ttl_seconds) is not int or ttl_seconds <= 0:
            raise ValueError("Redis cache TTL must be a positive integer")
        self.client = client
        self.ttl_seconds = ttl_seconds
        self.connection_errors = connection_errors
        self._retry_after = 0.0

    @classmethod
    def from_url(cls, url, *, ttl_seconds=300):
        try:
            from redis import Redis
            from redis.backoff import NoBackoff
            from redis.exceptions import RedisError
            from redis.retry import Retry
        except ImportError:
            raise RuntimeError("Redis cache requires requirements-rag-redis.txt") from None
        client = Redis.from_url(url, socket_connect_timeout=0.15, socket_timeout=0.15,
                                retry=Retry(NoBackoff(), 0))
        try:
            return cls(client, ttl_seconds=ttl_seconds, connection_errors=(RedisError, OSError))
        except ValueError:
            client.close()
            raise

    @staticmethod
    def key(dataset_id, embedding, query, meeting_id, top_k, snapshots, permissions):
        return "conferenceassistant:vector-search:v1:" + digest([
            dataset_id, embedding, query, meeting_id, top_k,
            sorted(snapshots), None if permissions is None else sorted(permissions),
        ])

    def _unavailable(self, exc):
        self._retry_after = time.monotonic() + 5
        record_redis_cache("error")
        logger.warning("Redis search cache temporarily unavailable (%s)", type(exc).__name__)

    def get(self, key, top_k):
        if time.monotonic() < self._retry_after:
            record_redis_cache("circuit_open")
            return None
        try:
            value = self.client.get(key)
        except self.connection_errors as exc:
            self._unavailable(exc)
            return None
        if not value or len(value) > 65536:
            record_redis_cache("miss")
            return None
        try:
            rows = json.loads(value)
            if not isinstance(rows, list) or not 0 < len(rows) <= top_k:
                record_redis_cache("miss")
                return None
            seen = set()
            for row in rows:
                if not isinstance(row, list) or len(row) != 2:
                    record_redis_cache("miss")
                    return None
                chunk_id, distance = row
                if (not isinstance(chunk_id, str) or chunk_id in seen
                        or type(distance) not in (int, float) or not math.isfinite(distance)):
                    record_redis_cache("miss")
                    return None
                seen.add(chunk_id)
            record_redis_cache("hit")
            return rows
        except (ValueError, OverflowError, RecursionError):
            record_redis_cache("miss")
            return None

    def put(self, key, ranked):
        if not ranked or time.monotonic() < self._retry_after:
            return
        try:
            self.client.set(key, json.dumps(ranked), ex=self.ttl_seconds)
        except self.connection_errors as exc:
            self._unavailable(exc)

    def close(self):
        self.client.close()
