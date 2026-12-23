import json
import io
import tempfile
import unittest
import time
import threading
import subprocess
import sys
from unittest.mock import patch
from pathlib import Path

from meeting_rag.processing import LeaseLost, MaterialProcessor, TaskStore, run_worker
from meeting_rag.chunks import build_chunks
from meeting_rag.service import RagService
from functools import partial
from fastapi.testclient import TestClient
from meeting_rag.agent_api import create_agent_app


class AudioGapRecoveryTests(unittest.TestCase):
    def test_contextual_closure_requires_agreement_and_preserves_rows(self):
        import numpy as np
        from meeting_rag.asr_review import recover_contextual_closures, shared_closure_phrase
        first = "请委员到分工小组间讨论"
        second = "请委员到分工小组提案讨论"
        self.assertEqual(shared_closure_phrase(first, second), "请委员到分工小组…讨论")
        self.assertEqual(shared_closure_phrase("建议提交小组讨论", "建议不提交小组讨论"), "")
        self.assertEqual(shared_closure_phrase("提交小组讨论", "不提交小组讨论"), "")
        self.assertEqual(shared_closure_phrase("报告通过", "报告公布"), "")
        rows = [{"start": 1, "end": 4, "text": "当中提到的各项建议"},
                {"start": 4, "end": 5, "text": "好"},
                {"start": 5, "end": 8, "text": "供销组间矛盾"},
                {"start": 8, "end": 10, "text": "继续"}]
        with patch("meeting_rag.audio_speakers.decode", return_value=np.zeros(120 * 16000)):
            result = recover_contextual_closures("public.wav", rows, lambda _: first, lambda *_: second)
        self.assertTrue(all(row in result for row in rows))
        additions = [row for row in result if row.get("recovered_from_context")]
        self.assertEqual(len(additions), 1)
        self.assertIn("分工小组", additions[0]["text"])

    def test_overlap_recovery_preserves_original_and_requires_dual_confirmation(self):
        import numpy as np
        from unittest.mock import Mock
        from meeting_rag.audio_speakers import recover_overlap_confirmations

        rows = [{"start": 0, "end": 3, "text": "继续讨论", "speaker_id": "Speaker_1"},
                {"start": 4, "end": 6, "text": "这样可以，好", "speaker_id": "Speaker_2"}]
        detector = Mock()
        detector.windows.return_value = [(1, 1.7), (2, 2.6), (4.4, 5), (7, 7.6)]
        recognize = Mock(side_effect=["对。", "行。", "好。"])
        verify = Mock(side_effect=["對", "其他"])
        with patch("meeting_rag.audio_speakers.decode", return_value=np.zeros(8 * 16000)):
            result = recover_overlap_confirmations("meeting.wav", rows, detector, recognize, verify)
        self.assertEqual(result, [rows[0], {"start": 1, "end": 1.7, "text": "对。", "speaker_id": "Unknown",
                                          "recovered_from_overlap": True}, rows[1]])
        self.assertEqual(verify.call_count, 2)

    def test_speaker_clustering_centers_anisotropic_room_vectors_and_guards_single_speaker(self):
        import numpy as np
        from meeting_rag.audio_speakers import cluster_speaker_vectors

        rng = np.random.default_rng(7)
        bias = np.zeros(32, dtype=np.float32)
        bias[0] = 4.0
        dirs = []
        for k in range(3):
            v = np.zeros(32, dtype=np.float32)
            v[k + 1] = 1.0
            dirs.append(v)
        truth, vecs = [], []
        for k, base in enumerate(dirs):
            for _ in range(5):
                x = bias + base + 0.1 * rng.standard_normal(32).astype(np.float32)
                vecs.append(x / np.linalg.norm(x))
                truth.append(k)
        labels = cluster_speaker_vectors(vecs)
        self.assertEqual(len(set(labels)), 3)
        self.assertNotIn(-1, labels)
        for k in range(3):
            self.assertEqual(len({labels[i] for i, t in enumerate(truth) if t == k}), 1)
        # Single-speaker recording stays in one group.
        mono = []
        for _ in range(10):
            x = bias + dirs[0] + 0.08 * rng.standard_normal(32).astype(np.float32)
            mono.append(x / np.linalg.norm(x))
        self.assertEqual(set(cluster_speaker_vectors(mono)), {0})

    def test_contextual_review_selects_only_literal_audio_term_alternatives(self):
        from unittest.mock import Mock
        import numpy as np
        from meeting_rag.asr_review import review_contextual_terms, term_alternatives

        rows = [{"start": 1, "end": 5, "text": "市场部发放调查文件并收集反馈。"}]
        client = Mock()
        client.complete_json.return_value = {"选择": [1, 99]}
        with patch("meeting_rag.asr_review.decode", return_value=np.zeros(5 * 16000)):
            reviewed = review_contextual_terms("meeting.wav", rows, lambda _: "市场部发放调查问卷并收集反馈。", client)
        self.assertEqual(reviewed[0]["text"], "市场部发放调查问卷并收集反馈。")
        self.assertEqual(reviewed[0]["asr_original_text"], rows[0]["text"])
        self.assertEqual(term_alternatives("会议明确不同意此方案", "会议明确很同意此方案"), [])
        self.assertEqual(term_alternatives("会议确定第三项指标", "会议确定第二项指标"), [])
        self.assertEqual(term_alternatives("本次会议同意方案", "本次会议异意方案"), [])

    def test_chinese_script_comparison_preserves_polarity_and_uses_literal_candidate(self):
        from meeting_rag.asr_review import term_alternatives

        original = "委員會表決附議不成立。"
        proposals = term_alternatives(original, "委员会表决覆议不成立。")
        self.assertEqual(len(proposals), 1)
        start, end, new = proposals[0]
        self.assertEqual(original[:start] + new + original[end:], "委員會表決覆議不成立。")
        self.assertEqual(term_alternatives(original, "委员会表决覆议已成立。"), [])

    def test_name_length_repair_requires_opt_in_and_preserves_decisions(self):
        from meeting_rag.asr_review import term_alternatives
        original = "会议确认马太溪堰塞湖需要处理"
        candidate = "会议确认马太鞍溪堰塞湖需要处理"
        self.assertEqual(term_alternatives(original, candidate), [])
        proposed = term_alternatives(original, candidate, allow_length_changes=True)
        self.assertEqual(len(proposed), 1)
        start, end, word = proposed[0]
        self.assertEqual(original[:start] + word + original[end:], candidate)
        self.assertEqual(term_alternatives("会议确认该方案已经通过需要执行", "会议确认该方案还没通过需要执行", allow_length_changes=True), [])

    def test_upload_glossary_merges_only_aligned_name_edits(self):
        from meeting_rag.audio_speakers import merge_glossary_rows
        original = [{"start": 0, "end": 5, "text": "会议确认马太溪堰塞湖需要处理，预算为80万元。"}]
        hinted = [{"start": 0, "end": 5, "text": "会议确认马太鞍溪堰塞湖需要处理，预算为90万元。"}]
        merged = merge_glossary_rows(original, hinted, "马太鞍溪")
        self.assertEqual(merged[0]["text"], "会议确认马太鞍溪堰塞湖需要处理，预算为80万元。")
        self.assertEqual(merged[0]["asr_original_text"], original[0]["text"])
        self.assertEqual(merge_glossary_rows(original, [{"text":"马太鞍溪"}], "马太鞍溪"), original)

    def test_audio_window_reader_reuses_pcm_and_keeps_exact_sample_boundaries(self):
        import numpy as np
        from meeting_rag.audio_speakers import AudioWindowReader
        reads = []
        def decoder(path, start, end):
            reads.append((start, end))
            return np.arange(round(start * 16000), round(end * 16000), dtype=np.float32)
        reader = AudioWindowReader("meeting.wav", window_seconds=4, decoder=decoder)
        self.assertEqual(reader.read(1, 1.5)[0], 16000)
        self.assertEqual(reader.read(2, 2.5)[-1], 39999)
        self.assertEqual(len(reads), 1)
        self.assertEqual(reader.read(6, 7)[0], 96000)
        self.assertEqual(len(reads), 2)

    def test_sparse_speech_requires_agreeing_richer_transcriptions(self):
        import numpy as np
        from meeting_rag.audio_speakers import recheck_uncertain_rows

        rows = [{"start": 0, "end": 8, "text": "衣"},
                {"start": 8, "end": 10, "text": "质量达标", "_confidence": 0.9}]
        samples = np.zeros(10 * 16000)
        result = recheck_uncertain_rows(samples, rows, lambda _: "我们要加强产品质量检查",
                                        lambda audio, proposal: "我们要加强产品质量检查。")
        self.assertEqual(result[0]["text"], "我们要加强产品质量检查。")
        self.assertEqual(result[0]["asr_original_text"], "衣")
        self.assertEqual(result[1], rows[1])
        self.assertEqual(recheck_uncertain_rows(samples, rows, lambda _: "另一个说法",
                                               lambda audio, proposal: "无法确定"), rows)

    def test_short_gaps_require_voiced_audio_and_decoder_agreement(self):
        import numpy as np
        from meeting_rag.audio_speakers import recover_short_gaps

        rows = [{"start": 0, "end": 3, "text": "请各组准备"},
                {"start": 5, "end": 7, "text": "下一项"}]
        with patch("meeting_rag.audio_speakers.decode", return_value=np.zeros(2 * 16000)), \
                patch("faster_whisper.vad.get_speech_timestamps", return_value=[{"start": 8000, "end": 16000}]):
            result = recover_short_gaps("meeting.wav", rows, lambda _: "好。", lambda audio, text: "好")
            self.assertEqual(result[1]["text"], "好。")
            self.assertEqual((result[1]["start"], result[1]["end"]), (3.5, 4))
            self.assertTrue(result[1]["short_gap_recovery"])
            self.assertEqual(recover_short_gaps("meeting.wav", rows, lambda _: "好", lambda audio, text: "不"), rows)
            with_tail = recover_short_gaps("meeting.wav", rows, lambda _: "好", lambda audio, text: "好", duration=9)
            self.assertEqual((with_tail[-1]["start"], with_tail[-1]["end"]), (7.5, 8))

    def test_chunk_boundary_rechecks_only_audio_not_covered_by_original_rows(self):
        import numpy as np
        from meeting_rag.audio_speakers import reconcile_gap_rows

        first = {"start": 0, "end": 4, "text": "原始发言"}
        next_row = {"start": 10, "end": 12, "text": "后续发言"}
        overlap = {"start": 3, "end": 11, "text": "含有重复内容", "recovered_from_gap": True}
        clean = {"start": 14, "end": 16, "text": "独立补识别", "recovered_from_gap": True}
        with patch("meeting_rag.audio_speakers.decode", return_value=np.zeros(6 * 16000)) as decode:
            result = reconcile_gap_rows("meeting.wav", [first, overlap, next_row, clean], lambda _: "继续讨论")
        decode.assert_called_once_with("meeting.wav", 4, 10)
        self.assertEqual(result, [first, {"start": 4, "end": 10, "text": "继续讨论",
                                          "recovered_from_gap": True}, next_row, clean])

    def test_voiced_gap_is_recovered_without_overwriting_existing_rows(self):
        import numpy as np
        from meeting_rag.audio_speakers import recover_voiced_gaps

        rows = [{"start": 2, "end": 4, "text": "议题开始"},
                {"start": 14, "end": 16, "text": "下一个议题"}]
        samples = np.zeros(30 * 16000, dtype=np.float32)
        speech = [{"start": 2 * 16000, "end": 4 * 16000},
                  {"start": 4 * 16000 + 4800, "end": 5 * 16000 + 8000}]
        with patch("faster_whisper.vad.get_speech_timestamps", side_effect=[speech, []]):
            result = recover_voiced_gaps(samples, rows, lambda _: "继续讨论")
        self.assertEqual(result[0], rows[0])
        self.assertEqual(result[2], rows[1])
        self.assertEqual(result[1], {"start": 6, "end": 9.5, "text": "继续讨论", "recovered_from_gap": True})

    def test_silence_and_repeated_stock_text_are_not_inserted(self):
        import numpy as np
        from meeting_rag.audio_speakers import recover_voiced_gaps

        rows = [{"start": 0, "end": 1, "text": "原始发言"}]
        samples = np.zeros(12 * 16000, dtype=np.float32)
        with patch("faster_whisper.vad.get_speech_timestamps", return_value=[]):
            self.assertEqual(recover_voiced_gaps(samples, rows, lambda _: self.fail("silence decoded")), rows)
        with patch("faster_whisper.vad.get_speech_timestamps", return_value=[{"start": 0, "end": 32000}]):
            self.assertEqual(recover_voiced_gaps(samples, rows, lambda _: "请不吝点赞订阅转发打赏"), rows)


class ProcessingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = TaskStore(root / "jobs.sqlite3", root / "storage", max_bytes=10000)

    def tearDown(self):
        self.tmp.cleanup()

    def test_expired_owner_cannot_write_before_reclaim(self):
        task_id = self.store.submit_file("m-lease", "meeting.txt", b"lease check")
        with patch("meeting_rag.processing._now", return_value=100):
            self.store.claim("old", lease_seconds=10)
            self.store.update(task_id, stage="reading", progress=5, worker_id="old")
        with patch("meeting_rag.processing._now", return_value=110):
            self.assertFalse(self.store.renew(task_id, "old"))
            self.assertFalse(self.store.fail(task_id, "stale failure", "old"))
            with self.assertRaises(LeaseLost):
                self.store.update(task_id, stage="stale", progress=99, worker_id="old")
            with self.assertRaises(LeaseLost):
                self.store.finish(task_id, {"index_status": "pending"}, "old")
            task = self.store.get_task(task_id)
            self.assertEqual((task["status"], task["progress"], task["lease_until"]), ("running", 5, 110))
            self.assertIsNone(task["result_path"])
            self.assertEqual(list((self.store.storage_dir / "results").glob("*.json")), [])
            self.assertIsNone(self.store.claim_index("indexer"))
            with patch("meeting_rag.processing.pid_alive", return_value=False):
                self.assertEqual(self.store.claim("new")["task_id"], task_id)
            self.store.finish(task_id, {"index_status": "pending"}, "new")
        self.assertEqual(self.store.get_task(task_id)["status"], "succeeded")
        self.assertEqual(self.store.claim_index("indexer")["task_id"], task_id)

    def test_upload_is_streamed_and_idempotent(self):
        task = self.store.submit_stream("m1", "notes.txt", io.BytesIO(b"a\nb\n"))
        same = self.store.submit_file("m1", "notes.txt", b"a\nb\n")
        self.assertEqual(task, same)

    def test_upload_glossary_is_durable_and_part_of_deduplication(self):
        one = self.store.submit_stream("m1", "meeting.wav", io.BytesIO(b"wave"), asr_hotwords="马太鞍溪、内政部")
        same = self.store.submit_stream("m1", "meeting.wav", io.BytesIO(b"wave"), asr_hotwords="马太鞍溪,内政部,内政部")
        plain = self.store.submit_stream("m1", "meeting.wav", io.BytesIO(b"wave"))
        self.assertEqual(one, same)
        self.assertNotEqual(one, plain)
        self.assertEqual(self.store.get_task(one)["checkpoint"]["asr_hotwords"], "马太鞍溪、内政部")
        self.assertFalse(self.store.get_task(plain)["checkpoint"].get("asr_hotwords"))
        with self.assertRaises(ValueError):
            self.store.submit_stream("m1", "notes.txt", io.BytesIO(b"text"), asr_hotwords="内政部")

    def test_recording_requires_contiguous_parts_and_deduplicates(self):
        session = self.store.create_session("m1")["session_id"]
        with self.assertRaises(ValueError):
            self.store.save_part(session, 1, b"part")
        self.store.save_part(session, 0, b"one")
        self.assertEqual(self.store.save_part(session, 0, b"one")["sequence"], 0)
        def fake_rebuild(command, **kwargs):
            Path(command[-1]).write_bytes(b"decoded-media-substitute")
            return type("Run", (), {"returncode": 0})()
        # This is a recording-state test. Actual codecs are tested separately.
        with patch("meeting_rag.processing.media_tool", return_value="test-tool"), patch("meeting_rag.processing.subprocess.run", side_effect=fake_rebuild), patch("meeting_rag.processing.decode_check"), patch("meeting_rag.processing.audio_duration", return_value=1):
            task = self.store.finalize_session(session)
        self.assertEqual(self.store.finalize_session(session), task)
        with self.assertRaises(ValueError):
            self.store.save_part(session, 1, b"late")
        self.assertTrue(self.store.get_task(task))

    def test_recording_expected_part_count_rejects_missing_chunk(self):
        session = self.store.create_session("m1")["session_id"]
        self.store.save_part(session, 0, b"one")
        with self.assertRaises(ValueError):
            self.store.finalize_session(session, expected_parts=2)

    def test_recording_process_exit_can_retry_after_lease_expiry(self):
        session = self.store.create_session("m1")["session_id"]
        self.store.save_part(session, 0, b"one")
        child = """import os, sys
from meeting_rag.processing import TaskStore
store = TaskStore(sys.argv[1], sys.argv[2])
store._rebuild_recording = lambda *_: os._exit(17)
store.finalize_session(sys.argv[3])
"""
        run = subprocess.run([sys.executable, "-c", child, str(self.store.db_path),
                              str(self.store.storage_dir), session], timeout=15)
        self.assertEqual(run.returncode, 17)
        with self.assertRaisesRegex(ValueError, "being finalized"):
            self.store.finalize_session(session)
        with self.store._connect() as db:
            db.execute("UPDATE recording_sessions SET finalize_until=0 WHERE session_id=?", (session,))
        def rebuild(_, joined, temp):
            temp.write_bytes(b"retry output")
            return "a" * 64
        with patch.object(self.store, "_rebuild_recording", side_effect=rebuild):
            task = self.store.finalize_session(session)
        self.assertEqual(Path(self.store.get_task(task)["input_path"]).read_bytes(), b"retry output")
        self.assertEqual(self.store.finalize_session(session), task)

    def test_expired_index_attempt_cannot_publish_after_reclaim(self):
        task = self.store.submit_file("m1", "notes.txt", b"index me")
        run_worker(self.store, MaterialProcessor(self.store), once=True)
        self.assertEqual(self.store.claim_index("old")["task_id"], task)
        self.assertTrue(self.store.renew_index(task, "old"))
        store = self.store
        class Index:
            identity = "test"
            def upsert(self, chunks, snapshot): pass
            def delete(self, ids): pass
            def verify(self, chunks, snapshot):
                with store._connect() as db:
                    db.execute("UPDATE index_jobs SET lease_until=0 WHERE task_id=?", (task,))
                self.reclaimed = store.claim_index("new")["task_id"]
        index = Index()
        service = RagService(Path(self.tmp.name) / "rag.sqlite", index)
        try:
            chunks = build_chunks("m1", "meeting", minutes="index me")
            with self.assertRaises(LeaseLost):
                service.ingest_chunks(chunks, index_lease=partial(store.index_lease, task, "old"))
            self.assertEqual(index.reclaimed, task)
            self.assertIsNone(service.db.execute("SELECT ready_version FROM meetings").fetchone()[0])
            self.assertFalse(store.renew_index(task, "old"))
            store.fail_index(task, "old", "stale error")
            self.assertEqual(store.task_progress(task)[1], "running")
            index.verify = lambda *_: None
            service.ingest_chunks(chunks, index_lease=partial(store.index_lease, task, "new"))
            self.assertEqual(store.task_progress(task)[1], "ready")
        finally:
            service.close()

    def test_expired_recording_attempt_cannot_replace_new_output(self):
        session = self.store.create_session("m1")["session_id"]
        self.store.save_part(session, 0, b"one")
        def replacement(_, joined, temp):
            temp.write_bytes(b"winning output")
            return "b" * 64
        def stale(_, joined, temp):
            with self.store._connect() as db:
                db.execute("UPDATE recording_sessions SET finalize_until=0 WHERE session_id=?", (session,))
            with patch.object(self.store, "_rebuild_recording", side_effect=replacement):
                self.store.finalize_session(session)
            temp.write_bytes(b"stale output")
            return "a" * 64
        with patch.object(self.store, "_rebuild_recording", side_effect=stale):
            with self.assertRaises(LeaseLost):
                self.store.finalize_session(session)
        task = self.store.finalize_session(session)
        self.assertEqual(Path(self.store.get_task(task)["input_path"]).read_bytes(), b"winning output")

    def test_config_version_separates_business_idempotency(self):
        first = self.store.submit_file("m1", "notes.txt", b"same", config_version="v1")
        second = self.store.submit_file("m1", "notes.txt", b"same", config_version="v2")
        self.assertNotEqual(first, second)

    def test_text_worker_persists_result_and_index_pending(self):
        task = self.store.submit_file("m1", "notes.txt", "first line\nsecond line".encode())
        run_worker(self.store, MaterialProcessor(self.store, summarizer=lambda text: "summary"), once=True)
        row = self.store.get_task(task)
        self.assertEqual(row["status"], "succeeded")
        result = json.loads(Path(row["result_path"]).read_text(encoding="utf-8"))
        self.assertEqual(result["summary"], "summary")
        self.assertEqual(result["index_status"], "pending")
        self.assertEqual(result["segments"][0]["line_start"], 1)
        self.assertEqual(result["summary_sources"][0]["line_start"], 1)
        self.assertGreaterEqual(result["processing_timings_seconds"]["total_worker"], 0)
        self.assertIn("reading", result["processing_timings_seconds"])
        self.assertIn("minutes", result["processing_timings_seconds"])

    def test_failed_job_retries_once_then_fails(self):
        task2 = self.store.submit_file("m1", "notes-bad.txt", b"\xff")
        run_worker(self.store, MaterialProcessor(self.store), once=True)
        self.assertIn(self.store.get_task(task2)["status"], ("queued", "failed"))

    def test_http_upload_returns_durable_task(self):
        app = create_agent_app(type("Service", (), {"db": type("DB", (), {"execute": lambda *_: type("C", (), {"fetchone": lambda self: None, "fetchall": lambda self: []})()})()})(), object(), processing_store=self.store, graph_factory=lambda *a, **k: None)
        response = TestClient(app).post("/api/process/upload", data={"meeting_id": "m-http"}, files={"file": ("notes.txt", b"hello", "text/plain")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.get_task(response.json()["task_id"])["status"], "queued")

    def test_audio_upload_with_new_hotwords_creates_new_processing_version(self):
        api = TestClient(create_agent_app(object(), object(), processing_store=self.store))
        def submit():
            return api.post("/api/process/upload", data={"meeting_id": "m-words"},
                            files={"file": ("sample.wav", b"same audio", "audio/wav")}).json()["task_id"]
        with patch.dict("os.environ", {"CONFERENCE_ASR_HOTWORDS": ""}):
            original = submit()
            self.assertEqual(submit(), original)
        with patch.dict("os.environ", {"CONFERENCE_ASR_HOTWORDS": "示例业务术语"}):
            new = submit()
            self.assertNotEqual(new, original)
            self.assertEqual(submit(), new)

    def test_api_owned_index_queue_marks_ready_after_probe(self):
        class DB:
            def execute(self, *args):
                return type("Cursor", (), {"fetchone": lambda self: None, "fetchall": lambda self: []})()
        class Service:
            db = DB()
            def __init__(self): self.indexed = []
            def ingest_chunks(self, chunks): self.indexed.extend(chunks)
            def search(self, *args): return [{"chunk_id": self.indexed[0].chunk_id}] if self.indexed else []
        service = Service()
        task = self.store.submit_file("m-index", "notes.txt", b"indexed text")
        run_worker(self.store, MaterialProcessor(self.store), once=True)
        with TestClient(create_agent_app(service, object(), processing_store=self.store, graph_factory=lambda *a, **k: None)) as client:
            for _ in range(20):
                row = self.store.get_task(task)
                if row["status"] == "succeeded":
                    result = client.get(f"/api/process/tasks/{task}/result").json()
                    if result["index_status"] == "ready":
                        break
                time.sleep(0.05)
        self.assertEqual(result["index_status"], "ready")
        self.assertTrue(service.indexed)

    def test_index_failure_visible_in_result_and_sse(self):
        task = self.store.submit_file("m1", "notes.txt", b"index me")
        run_worker(self.store, MaterialProcessor(self.store), once=True)
        self.store.claim_index("worker")
        self.store.fail_index(task, "worker", "synthetic failure")
        client = TestClient(create_agent_app(object(), object(), processing_store=self.store))
        self.assertEqual(client.get(f"/api/process/tasks/{task}/result").json()["index_status"], "failed")
        self.assertEqual(client.get(f"/api/process/tasks/{task}").json()["index_status"], "failed")
        self.assertIn('"index_status": "failed"', client.get(f"/api/process/tasks/{task}/events").text)
        prior_result = client.get(f"/api/process/tasks/{task}/result").json()["transcript"]
        retry = f"/api/process/tasks/{task}/index/retry"
        self.assertEqual(client.post(retry).json()["index_status"], "queued")
        self.assertEqual(client.post(retry).json()["index_status"], "queued")
        self.assertEqual(self.store.claim_index("recovered")["task_id"], task)
        self.store.finish_index(task, "recovered")
        result = client.get(f"/api/process/tasks/{task}/result").json()
        self.assertEqual(result["index_status"], "ready")
        self.assertEqual(result["transcript"], prior_result)

    def test_audio_segment_checkpoint_resumes_only_missing_segments(self):
        task_id = self.store.submit_file("m-audio", "sample.wav", b"audio-fixture")
        calls = []
        def segmenter(path, work_dir, seconds, overlap):
            work_dir.mkdir(parents=True, exist_ok=True)
            rows = []
            for i in range(2):
                clip = work_dir / f"{i}.wav"
                clip.write_bytes(b"clip")
                rows.append({"segment_id": f"{i:06d}", "path": str(clip), "start": i * 2.0,
                             "end": (i + 1) * 2.0, "decode_start": i * 2.0, "decode_end": (i + 1) * 2.0})
            return rows
        def transcriber(path):
            calls.append(path)
            if len(calls) == 2 and not getattr(self, "failed_once", False):
                self.failed_once = True
                raise RuntimeError("simulated interruption")
            index = 0 if path.endswith("0.wav") else 1
            return [{"start": 0.1, "end": 0.8, "text": f"part-{index}", "recovered_from_gap": index == 0}]
        processor = MaterialProcessor(self.store, transcriber=transcriber, segmenter=segmenter, segment_seconds=3)
        first = self.store.claim("worker-a")
        with self.assertRaises(RuntimeError):
            processor.process(first)
        checkpoint = self.store.get_task(task_id)["checkpoint"]
        self.assertEqual(list(checkpoint["completed"]), ["000000"])
        self.store.fail(task_id, "simulated interruption", "worker-a")
        run_worker(self.store, processor, once=True)
        result = json.loads(Path(self.store.get_task(task_id)["result_path"]).read_text(encoding="utf-8"))
        self.assertEqual([x["text"] for x in result["segments"]], ["part-0", "part-1"])
        self.assertTrue(result["segments"][0]["recovered_from_gap"])
        self.assertNotIn("recovered_from_gap", result["segments"][1])
        self.assertEqual(calls.count(calls[0]), 1)

    def test_lease_heartbeat_prevents_reclaim_during_slow_segment(self):
        task_id = self.store.submit_file("m-lease", "sample.wav", b"audio-fixture")
        entered = threading.Event()
        release = threading.Event()
        def segmenter(path, work_dir, seconds, overlap):
            work_dir.mkdir(parents=True, exist_ok=True)
            clip = work_dir / "0.wav"; clip.write_bytes(b"clip")
            return [{"segment_id": "000000", "path": str(clip), "start": 0.0, "end": 1.0, "decode_start": 0.0, "decode_end": 1.0}]
        def transcriber(path):
            entered.set()
            if not release.wait(8):
                raise TimeoutError("test did not release slow transcriber")
            return [{"start": 0.0, "end": 0.2, "text": "slow"}]
        worker = threading.Thread(target=run_worker, args=(self.store, MaterialProcessor(self.store, transcriber=transcriber, segmenter=segmenter, segment_seconds=3)), kwargs={"once": True, "lease_seconds": 0.7, "heartbeat_seconds": 0.1})
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            time.sleep(1.0)  # exceed the original lease with several heartbeat opportunities
            self.assertGreater(self.store.get_task(task_id)["lease_until"], time.time())
            self.assertIsNone(self.store.claim("other", lease_seconds=1))
        finally:
            release.set()
            worker.join(timeout=8)
        self.assertEqual(self.store.get_task(task_id)["status"], "succeeded")

    def test_old_worker_cannot_finish_after_lease_reclaimed(self):
        task_id = self.store.submit_file("m-owner", "notes.txt", b"owner")
        old = self.store.claim("old", lease_seconds=0.01)
        time.sleep(0.03)
        # Lease expiration alone must not steal from a living executor.
        self.assertIsNone(self.store.claim("premature", lease_seconds=10))
        with self.store._connect() as db:
            db.execute("UPDATE processing_tasks SET worker_pid=? WHERE task_id=?", (2147483647, task_id))
        new = self.store.claim("new", lease_seconds=10)
        self.assertEqual(new["task_id"], task_id)
        with self.assertRaises(RuntimeError):
            self.store.update(task_id, stage="stale", progress=99, worker_id="old")
        with self.assertRaises(RuntimeError):
            self.store.finish(task_id, {"index_status": "pending"}, "old")
        self.assertEqual(self.store.get_task(task_id)["worker_id"], "new")

    def test_separate_worker_process_restart_reuses_completed_audio_segment(self):
        task_id = self.store.submit_file("m-process", "sample.wav", b"audio-fixture")
        fixture = Path(__file__).with_name("processing_worker_fixture.py")
        command = [sys.executable, str(fixture), str(self.store.db_path), str(self.store.storage_dir)]
        first = subprocess.run(command + ["crash"], capture_output=True, text=True, timeout=15)
        self.assertEqual(first.returncode, 17, first.stderr)
        row = self.store.get_task(task_id)
        self.assertEqual(row["status"], "running")
        self.assertEqual(list(row["checkpoint"]["completed"]), ["000000"])
        time.sleep(max(0, row["lease_until"] - time.time()) + 0.05)  # dead process + expired lease
        second = subprocess.run(command + ["resume"], capture_output=True, text=True, timeout=15)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.store.get_task(task_id)["status"], "succeeded")
        calls = (self.store.storage_dir / "asr-calls.txt").read_text(encoding="ascii").splitlines()
        self.assertEqual(calls, ["0", "1", "1"])
        result = json.loads(Path(self.store.get_task(task_id)["result_path"]).read_text(encoding="utf-8"))
        self.assertEqual([segment["text"] for segment in result["segments"]], ["spoken-0", "spoken-1"])
        self.assertEqual(len(result["segments"]), 2)

    def test_audio_checkpoint_invalidated_by_input_or_asr_config_change(self):
        task_id = self.store.submit_file("m-config", "sample.wav", b"audio-v1")
        plans, calls = [], []
        def segmenter(path, work_dir, seconds, overlap):
            plans.append(Path(path).read_bytes())
            work_dir.mkdir(parents=True, exist_ok=True)
            clip = work_dir / "only.wav"; clip.write_bytes(b"clip")
            return [{"segment_id": "000000", "path": str(clip), "start": 0.0, "end": 1.0, "decode_start": 0.0, "decode_end": 1.0}]
        def transcriber(_):
            calls.append(1)
            return [{"start": 0.0, "end": 0.5, "text": "result"}]
        row = self.store.claim("worker-a")
        processor_a = MaterialProcessor(self.store, transcriber=transcriber, segmenter=segmenter, segment_seconds=3, asr_config_version="model-a")
        processor_a.process(row)
        updated_path = Path(row["input_path"]); updated_path.write_bytes(b"audio-v2")
        with self.store._connect() as db:
            db.execute("UPDATE processing_tasks SET status='running', worker_id=?, worker_pid=? WHERE task_id=?", ("worker-b", 2147483647, task_id))
        row = self.store.get_task(task_id)
        processor_b = MaterialProcessor(self.store, transcriber=transcriber, segmenter=segmenter, segment_seconds=3, asr_config_version="model-b")
        processor_b.process(row)
        self.assertEqual(plans, [b"audio-v1", b"audio-v2"])
        self.assertEqual(len(calls), 2)

    def test_local_asr_checkpoint_survives_json_roundtrip_and_reuses_model_config(self):
        task_id = self.store.submit_file("m-model-checkpoint", "sample.wav", b"audio-v1")
        model_dir = self.store.storage_dir / "fake-model"
        model_dir.mkdir()
        (model_dir / "model.bin").write_bytes(b"model fingerprint")
        calls = []
        def segmenter(path, work_dir, seconds, overlap):
            work_dir.mkdir(parents=True, exist_ok=True)
            clip = work_dir / "only.wav"; clip.write_bytes(b"clip")
            return [{"segment_id": "000000", "path": str(clip), "start": 0.0, "end": 1.0, "decode_start": 0.0, "decode_end": 1.0}]
        class LocalASR:
            def __call__(self, path):
                calls.append(path)
                return [{"start": 0.0, "end": 0.5, "text": "model output"}]
        with patch.dict("os.environ", {"CONFERENCE_ASR_MODEL_DIR": str(model_dir),
                                       "CONFERENCE_SPEAKER_MODEL": ""}), \
             patch("meeting_rag.audio_speakers.WhisperTranscriber", return_value=LocalASR()):
            task = self.store.claim("worker-a")
            first = MaterialProcessor(self.store, segmenter=segmenter, segment_seconds=3,
                                      summarizer=lambda _: (_ for _ in ()).throw(RuntimeError("stop after ASR")))
            with self.assertRaisesRegex(RuntimeError, "stop after ASR"):
                first.process(task)
            self.assertEqual(len(calls), 1)
            self.store.fail(task_id, "simulated interruption", "worker-a")
            task = self.store.claim("worker-b")
            second = MaterialProcessor(self.store, segmenter=segmenter, segment_seconds=3)
            result = second.process(task)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["transcript"], "model output")


if __name__ == "__main__":
    unittest.main()
