import unittest
from unittest.mock import Mock

from fastapi.testclient import TestClient

from meeting_rag.agent_api import create_agent_app
from meeting_rag.observability import (
    METRICS,
    MetricsRegistry,
    estimate_llm_cost_cny,
    normalize_route,
    record_db_query,
    record_llm_call,
    record_rag_search,
    record_redis_cache,
)
from meeting_rag.search_cache import RedisSearchCache


class ObservabilityTests(unittest.TestCase):
    def test_route_normalization_collapses_ids(self):
        self.assertEqual(
            normalize_route("/api/process/tasks/5f362a7e-ed59-4140-b5eb-be74a834cc68/result"),
            "/api/process/tasks/:id/result",
        )
        self.assertEqual(normalize_route("/api/actions/123456/progress"), "/api/actions/:id/progress")

    def test_prometheus_text_exposition_contains_counters_and_histograms(self):
        reg = MetricsRegistry()
        reg.inc("test_requests_total", 2, help_text="Test count.", route="/a")
        reg.observe("test_duration_seconds", 0.02, help_text="Test latency.", route="/a")
        reg.observe("test_duration_seconds", 0.3, help_text="Test latency.", route="/a")
        text = reg.render_prometheus([("test_gauge", "Test gauge.", 42.0, {"env": "ci"})])
        self.assertIn("# TYPE test_requests_total counter", text)
        self.assertIn('test_requests_total{route="/a"} 2.0', text)
        self.assertIn("# TYPE test_duration_seconds histogram", text)
        self.assertIn('test_duration_seconds_count{route="/a"} 2', text)
        self.assertIn('test_gauge{env="ci"} 42.0', text)

    def test_metrics_endpoint_and_trace_header(self):
        class FakeService:
            def list_meetings(self, **kwargs):
                return {"meetings": [], "next_cursor": None}

        app = create_agent_app(FakeService(), Mock(), graph_factory=lambda *a, **kw: None)
        client = TestClient(app)
        resp = client.get("/api/agent/mode")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.headers.get("X-Trace-Id"))
        metrics = client.get("/metrics")
        self.assertEqual(metrics.status_code, 200)
        self.assertIn("text/plain", metrics.headers["content-type"])
        self.assertIn("ca_http_requests_total", metrics.text)
        self.assertIn("ca_http_request_duration_seconds_bucket", metrics.text)

    def test_redis_cache_records_hit_miss_and_degrade(self):
        before = METRICS.snapshot_counts()
        fake = Mock()
        fake.get.return_value = None
        cache = RedisSearchCache(fake)
        self.assertIsNone(cache.get("k1", 5))
        fake.get.return_value = '[["c1", 0.1]]'
        self.assertEqual(cache.get("k2", 5), [["c1", 0.1]])
        fake.get.side_effect = OSError("redis down")
        self.assertIsNone(cache.get("k3", 5))
        self.assertIsNone(cache.get("k4", 5))  # circuit_open
        after = METRICS.snapshot_counts()
        self.assertGreater(after.get('ca_redis_cache_requests_total{result="miss"}', 0),
                           before.get('ca_redis_cache_requests_total{result="miss"}', 0))
        self.assertGreater(after.get('ca_redis_cache_requests_total{result="hit"}', 0),
                           before.get('ca_redis_cache_requests_total{result="hit"}', 0))
        self.assertGreater(after.get("ca_redis_degrade_total", 0),
                           before.get("ca_redis_degrade_total", 0))

    def test_rag_db_llm_helpers_record_metrics(self):
        before = METRICS.snapshot_counts()
        record_rag_search("rerank", 0.45, reranked=True, rerank_seconds=0.21)
        record_db_query("mysql", 0.25)
        record_llm_call("test-model", 1.2, ok=True, prompt_tokens=1000, cached_tokens=200, completion_tokens=100)
        record_llm_call("test-model", 0.5, ok=False)
        after = METRICS.snapshot_counts()
        self.assertGreater(after.get("ca_rag_rerank_total", 0), before.get("ca_rag_rerank_total", 0))
        self.assertGreater(after.get('ca_db_slow_queries_total{backend="mysql"}', 0),
                           before.get('ca_db_slow_queries_total{backend="mysql"}', 0))
        self.assertGreater(after.get('ca_llm_requests_total{model="test-model",status="error"}', 0),
                           before.get('ca_llm_requests_total{model="test-model",status="error"}', 0))
        self.assertAlmostEqual(estimate_llm_cost_cny(1_000_000, 0, 0), 0.30)


if __name__ == "__main__":
    unittest.main()
