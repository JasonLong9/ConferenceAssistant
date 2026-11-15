import json
import unittest

from meeting_rag.chunks import build_chunks
from meeting_rag.search_cache import RedisSearchCache
from meeting_rag.service import RagService


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.fail_get = False
        self.fail_set = False
        self.get_calls = 0

    def get(self, key):
        self.get_calls += 1
        if self.fail_get:
            raise OSError("connection lost")
        return self.data.get(key)

    def set(self, key, value, *, ex):
        if self.fail_set:
            raise OSError("connection lost")
        self.data[key] = value
        self.ttl = ex


class CountingIndex:
    identity = "test-index"

    def __init__(self):
        self.chunks = {}
        self.searches = 0

    def upsert(self, chunks, snapshot):
        self.chunks.update((chunk.chunk_id, snapshot) for chunk in chunks)

    def verify(self, chunks, snapshot):
        pass

    def delete(self, ids):
        for chunk_id in ids:
            self.chunks.pop(chunk_id)

    def search(self, query, snapshots, top_k):
        self.searches += 1
        return [(chunk_id, 0.2) for chunk_id, snapshot in self.chunks.items()
                if snapshot in snapshots][:top_k]


class RedisSearchCacheTests(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.cache = RedisSearchCache(self.redis, ttl_seconds=60)
        self.index = CountingIndex()
        self.service = RagService(":memory:", self.index, search_cache=self.cache)
        self.addCleanup(self.service.close)
        self.service.ingest_chunks(build_chunks("a", "A", minutes="预算十万元"))
        self.service.ingest_chunks(build_chunks("b", "B", minutes="预算二十万元"))

    def test_repeat_search_reuses_ranking_and_keeps_text_in_sqlite(self):
        first = self.service.search("预算", "a", 1)
        self.assertEqual(self.service.search("预算", "a", 1), first)
        self.assertEqual(self.index.searches, 1)
        self.assertEqual(self.redis.ttl, 60)
        self.assertEqual(json.loads(next(iter(self.redis.data.values()))), [[first[0]["chunk_id"], 0.2]])
        self.service.search("预算", "a", 2)
        self.service.search("另一问题", "a", 1)
        self.assertEqual(self.index.searches, 3)

    def test_replacement_and_deletion_change_global_and_scoped_results(self):
        self.service.search("预算")
        self.service.search("预算", "a")
        self.service.ingest_chunks(build_chunks("a", "A", minutes="预算四十万元"))
        self.assertEqual(self.service.search("预算", "a")[0]["content"], "预算四十万元")
        self.assertEqual({row["content"] for row in self.service.search("预算")}, {"预算四十万元", "预算二十万元"})
        self.service.delete_meeting("a")
        self.assertEqual([row["meeting_id"] for row in self.service.search("预算")], ["b"])
        with self.assertRaises(KeyError):
            self.service.search("预算", "a")

    def test_permissions_filter_retrieval_and_partition_cache(self):
        self.assertEqual(len(self.service.search("预算")), 2)
        for meeting in ("a", "b", "a"):
            docs = self.service.search("预算", allowed_meeting_ids={meeting})
            self.assertEqual([row["meeting_id"] for row in docs], [meeting])
        self.assertEqual(self.index.searches, 3)
        self.assertEqual(self.service.search("预算", allowed_meeting_ids=set()), [])
        with self.assertRaises(KeyError):
            self.service.search("预算", "a", allowed_meeting_ids={"b"})

    def test_cache_cannot_return_chunk_from_another_scope(self):
        foreign_id = self.service.search("预算", "b")[0]["chunk_id"]
        expected = self.service.search("预算", "a")
        key = next(reversed(self.redis.data))
        for invalid in (json.dumps([[foreign_id, 0.0]]), "[[null,0.0]]", "{broken"):
            self.redis.data[key] = invalid
            self.assertEqual(self.service.search("预算", "a"), expected)
        self.assertEqual(self.index.searches, 5)

    def test_redis_outage_falls_back_without_retrying_each_request(self):
        for failing_method in ("fail_get", "fail_set"):
            with self.subTest(method=failing_method):
                setattr(self.redis, failing_method, True)
                with self.assertLogs("meeting_rag.search_cache", level="WARNING"):
                    first = self.service.search(failing_method, "a")
                self.assertEqual(first[0]["content"], "预算十万元")
                attempts = self.redis.get_calls
                self.assertEqual(self.service.search(failing_method, "a"), first)
                self.assertEqual(self.redis.get_calls, attempts)
                setattr(self.redis, failing_method, False)
                self.cache._retry_after = 0.0
                self.assertEqual(self.service.search(failing_method, "a"), first)
                self.assertEqual(self.service.search(failing_method, "a"), first)
        self.assertEqual(self.index.searches, 6)

    def test_cache_key_isolated_between_databases(self):
        expected = self.service.search("预算", "a")
        other = RagService(":memory:", self.index, search_cache=self.cache)
        self.addCleanup(other.close)
        other.ingest_chunks(build_chunks("a", "A", minutes="预算十万元"))
        self.assertEqual(other.search("预算", "a"), expected)
        self.assertEqual(self.index.searches, 2)


if __name__ == "__main__":
    unittest.main()
