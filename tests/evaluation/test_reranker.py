import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation.reranker_run import evaluate, latency, metrics_row, run, summarize, validate_inputs
from meeting_rag.corpus import file_hash
from meeting_rag.hybrid import rrf_fuse
from meeting_rag.reranker import OnnxReranker, document_text, rerank


def fixture():
    chunks = [dict(chunk_id=cid, meeting_id=mid, meeting_name="Meeting", content=text,
                   source_type="transcript", speaker_id="Speaker_1", start_time=0., end_time=11.,
                   source_version="v1", chunk_index=i)
              for i, (cid, mid, text) in enumerate((("a", "m1", "wrong"), ("b", "m1", "right"), ("c", "m2", "other")))]
    questions = []
    for qid, mid, category, expected, relevant in (
        ("Q1", "m1", "single_fact", "answer", ["b"]),
        ("Q2", None, "cross_meeting", "answer", ["b", "c"]),
        ("Q3", "m1", "unanswerable", "refuse", []),
    ):
        questions.append(dict(id=qid, corpus_fingerprint="a" * 64, split="dev", category=category,
                              question="Where is right?", meeting_id=mid, expected_behavior=expected,
                              relevant_chunk_ids=relevant, annotation_status="reviewed",
                              reviewed_chunk_ids=[c["chunk_id"] for c in chunks if mid is None or c["meeting_id"] == mid],
                              reviewer="synthetic-unit-test", review_notes="Synthetic mechanism fixture only",
                              uncertainty="none", uncertainty_notes="", evidence_missing_notes="not present",
                              similar_content_notes="", limitations_acknowledged=True))
    vector_rows, bm25_rows, hybrid_rows = [], [], []
    for q in questions:
        allowed = [c for c in chunks if q["meeting_id"] is None or c["meeting_id"] == q["meeting_id"]]
        v = [dict(chunk_id=c["chunk_id"], meeting_id=c["meeting_id"], rank=i, distance=.1 * i)
             for i, c in enumerate(allowed, 1)]
        b = [dict(c, rank=i, bm25_score=3. - i) for i, c in enumerate(allowed, 1)]
        h = rrf_fuse(v, b, chunks, meeting_id=q["meeting_id"])
        vector_rows.append(metrics_row(q, v)); bm25_rows.append(metrics_row(q, b)); hybrid_rows.append(metrics_row(q, h))
    common = dict(corpus_fingerprint="a" * 64, questions_sha256="qsha", question_count=3, errors=[])
    vector = dict(common, index_fingerprint="vector", questions=vector_rows)
    bm25 = dict(common, index_fingerprint="bm25", questions=bm25_rows)
    hybrid = dict(common, vector_index_fingerprint="vector", bm25_index_fingerprint="bm25",
                  rrf={"rrf_k": 60, "source": "rank_only"}, questions=hybrid_rows, summary=summarize(hybrid_rows))
    return {"corpus_fingerprint": "a" * 64}, chunks, questions, vector, bm25, hybrid


class Scorer:
    provenance = {"fingerprint": "test-only", "backend": "injected-test-double"}
    load_ms = 0.

    def score_pairs(self, pairs):
        return [10. if document == "right" else 1. for _, document in pairs]


class RerankerTests(unittest.TestCase):
    def setUp(self):
        self.manifest, self.chunks, self.questions, self.vector, self.bm25, self.hybrid = fixture()

    def validate(self, **overrides):
        values = dict(manifest=self.manifest, chunks=self.chunks, questions=self.questions,
                      vector=self.vector, bm25=self.bm25, hybrid=self.hybrid, questions_sha="qsha")
        values.update(overrides)
        return validate_inputs(**values)

    def test_valid_inputs_and_vector_position_without_explicit_rank(self):
        for row in self.vector["questions"]:
            for candidate in row["ranked"]:
                candidate.pop("rank")
        self.validate()

    def test_rejects_fingerprint_missing_question_and_scope_drift(self):
        mutations = [lambda v: v.update(questions_sha256="bad"),
                     lambda v: v["questions"].pop(),
                     lambda v: v["questions"][0].update(meeting_id="m2"),
                     lambda v: v["questions"][0]["ranked"][0].update(chunk_id="c"),
                     lambda v: v["questions"][0]["ranked"][0].update(distance=float("nan"))]
        for mutate in mutations:
            bad = copy.deepcopy(self.vector); mutate(bad)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                self.validate(vector=bad)

    def test_rejects_unreviewed_labels_and_changed_parent_or_rrf_scores(self):
        questions = copy.deepcopy(self.questions); questions[0]["annotation_status"] = "draft"
        with self.assertRaises(ValueError): self.validate(questions=questions)
        for mutate in (lambda h: h.update(vector_index_fingerprint="bad"),
                       lambda h: h["questions"][0]["ranked"][0].update(rrf_score=0.5),
                       lambda h: h["questions"][0]["ranked"][0].update(content="altered")):
            bad = copy.deepcopy(self.hybrid); mutate(bad)
            with self.assertRaises(ValueError): self.validate(hybrid=bad)

    def test_rerank_preserves_provenance_and_candidate_set_without_mutating_inputs(self):
        candidates = [dict(c, rank=i, rrf_score=.1) for i, c in enumerate(self.chunks[:2], 1)]
        original = copy.deepcopy(candidates)
        rows = rerank("question", candidates, Scorer())
        self.assertEqual([c["chunk_id"] for c in rows], ["b", "a"])
        self.assertEqual(rows[0]["rrf_rank"], 2)
        for key in ("content", "source_version", "speaker_id", "start_time", "end_time"):
            self.assertEqual(rows[0][key], candidates[1][key])
        self.assertEqual(candidates, original)

    def test_tie_break_invalid_score_count_nonfinite_and_duplicates(self):
        candidates = [dict(c, rank=i) for i, c in enumerate(reversed(self.chunks[:2]), 1)]
        class Fixed:
            def __init__(self, values): self.values = values
            def score_pairs(self, pairs): return self.values
        rows = rerank("q", candidates, Fixed([1., 1.]))
        self.assertEqual([c["chunk_id"] for c in rows], ["a", "b"])
        for scores in ([1], [1, float("nan")], [1, float("inf")], [True, 1]):
            with self.assertRaises(ValueError): rerank("q", candidates, Fixed(scores))
        with self.assertRaises(ValueError): rerank("q", candidates + candidates, Scorer())
        self.assertEqual(rerank("q", [], Scorer()), [])

    def test_input_modes_exclude_labels_ranks_and_ids(self):
        chunk = dict(self.chunks[0], relevant_chunk_ids=["secret"], rank=42)
        self.assertEqual(document_text(chunk), "wrong")
        value = document_text(chunk, "metadata")
        self.assertIn("speaker_id: Speaker_1", value)
        self.assertIn("start_time: 0.0", value)
        for excluded in ("secret", "chunk_id", "source_version", "rank:"):
            self.assertNotIn(excluded, value)
        with self.assertRaises(ValueError): document_text(chunk, "invalid")

    def test_paired_metrics_refusal_exclusion_repeats_and_truncation(self):
        original = copy.deepcopy(self.hybrid)
        result = evaluate(self.chunks, self.questions, self.vector, self.bm25, self.hybrid, Scorer(), repeats=3)
        self.assertEqual(result["summary"]["rrf"]["1"]["answerable_count"], 2)
        self.assertEqual(result["summary"]["rrf"]["1"]["unanswerable_count"], 1)
        self.assertEqual(result["summary"]["reranked"]["1"]["hit_at_k"], 1.)
        self.assertIsNone(result["questions"][-1]["metric_deltas"]["1"])
        self.assertEqual(result["timing"]["reranker_ms"]["count"], 9)
        self.assertEqual(self.hybrid, original)
        short = evaluate(self.chunks, self.questions, self.vector, self.bm25, self.hybrid, Scorer(), candidate_depth=1, repeats=1)
        self.assertEqual(short["summary"]["reranked"]["3"]["recall_at_k"], 0.)
        for row in short["questions"]:
            self.assertEqual(row["before"]["ranked_ids"], row["after"]["ranked_ids"])

    def test_latency_percentiles_and_empty_samples(self):
        self.assertEqual(latency([1, 2, 3, 4, 5])["p95_ms"], 4.8)
        self.assertIsNone(latency([])["mean_ms"])

    def test_publish_is_atomic_preserves_inputs_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); source = root / "inputs"; source.mkdir()
            corpus = source / "corpus"; corpus.mkdir()
            for filename, value in (("manifest.json", self.manifest), ("chunks.jsonl", {})):
                (corpus / filename).write_text(json.dumps(value), encoding="utf-8")
            qpath = source / "questions.jsonl"
            qpath.write_text("\n".join(json.dumps(q) for q in self.questions), encoding="utf-8")
            sha = file_hash(qpath)
            paths = []
            for name, result in (("v", self.vector), ("b", self.bm25), ("h", self.hybrid)):
                result["questions_sha256"] = sha
                path = source / (name + ".json"); path.write_text(json.dumps(result), encoding="utf-8"); paths.append(path)
            model = root / "model"; model.mkdir()
            out = root / "run"
            args = (out, corpus, qpath, *paths, model)
            with patch("evaluation.reranker_run.load_corpus", return_value=(self.manifest, self.chunks)), patch("evaluation.reranker_run.OnnxReranker", return_value=Scorer()):
                result = run(*args, repeats=1)
                self.assertTrue((out / "report.md").is_file())
                self.assertEqual(json.loads((out / "results.json").read_text())["question_count"], 3)
                self.assertTrue(all(file_hash(p) == sha for p, sha in result["input_files_sha256"].items()))
                with self.assertRaises(FileExistsError): run(*args)
                with self.assertRaises(ValueError): run(source / "nested", *args[1:])

    def test_model_errors_and_unstable_rankings_fail_without_publishing(self):
        class Broken:
            def score_pairs(self, pairs): raise RuntimeError("failed model")
        with self.assertRaises(RuntimeError):
            evaluate(self.chunks, self.questions, self.vector, self.bm25, self.hybrid, Broken())
        class Unstable:
            calls = 0
            def score_pairs(self, pairs):
                self.calls += 1
                return [i * (1 if self.calls % 2 else -1) for i in range(len(pairs))]
        with self.assertRaisesRegex(ValueError, "nondeterministic"):
            evaluate(self.chunks, self.questions, self.vector, self.bm25, self.hybrid, Unstable(), repeats=2)

    def test_onnx_adapter_batches_pairs_and_rejects_wrong_logit_shape(self):
        import numpy as np
        from tokenizers import Tokenizer
        from tokenizers.models import WordLevel
        from tokenizers.pre_tokenizers import Whitespace
        from types import SimpleNamespace
        class Session:
            sizes = []
            bad_shape = False
            def __init__(self, *a, **k): pass
            def get_inputs(self): return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask")]
            def get_outputs(self): return [SimpleNamespace(name="logits")]
            def get_providers(self): return ["CPUExecutionProvider"]
            def run(self, names, inputs):
                n = len(inputs["input_ids"]); self.sizes.append(n)
                return [np.ones((n, 2 if self.bad_shape else 1))]
        with tempfile.TemporaryDirectory() as temp:
            model = Path(temp); (model / "onnx").mkdir()
            (model / "onnx/model.onnx").write_bytes(b"test double; not a real model")
            (model / "config.json").write_text('{"num_labels":1,"pad_token_id":0}')
            tokenizer = Tokenizer(WordLevel({"<pad>": 0, "[UNK]": 1, "question": 2, "right": 3}, unk_token="[UNK]"))
            tokenizer.pre_tokenizer = Whitespace(); tokenizer.save(str(model / "tokenizer.json"))
            with patch("onnxruntime.InferenceSession", Session):
                scorer = OnnxReranker(model, batch_size=2)
                self.assertEqual(scorer.score_pairs([("question", "right")] * 3), [1., 1., 1.])
                self.assertEqual(scorer.session.sizes, [2, 1])
                self.assertFalse(scorer.provenance["network_access"])
                scorer.session.bad_shape = True
                with self.assertRaises(ValueError): scorer.score_pairs([("question", "right")])
        with self.assertRaises(FileNotFoundError): OnnxReranker("nonexistent-reranker-directory")


if __name__ == "__main__":
    unittest.main()
