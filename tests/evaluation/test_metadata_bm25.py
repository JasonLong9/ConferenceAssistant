import unittest
import copy
import json
from pathlib import Path

from meeting_rag.metadata_bm25 import MetadataBM25Index, normalize, SOURCE_ALIASES
from evaluation.metadata_bm25_run import validate_experiment_inputs


CHUNKS = [
    {"chunk_id": "c1", "meeting_id": "m1", "meeting_name": "Meeting One", "content": "中央电视台的新闻联播", "source_type": "transcript", "speaker_id": "Speaker_1"},
    {"chunk_id": "c2", "meeting_id": "m1", "meeting_name": "Meeting One", "content": "好", "source_type": "transcript", "speaker_id": "Unknown"},
    {"chunk_id": "c3", "meeting_id": "m2", "meeting_name": "Meeting Two", "content": "监管安全", "source_type": "minutes", "speaker_id": None},
]


class MetadataBM25Tests(unittest.TestCase):
    def test_normalization_and_speaker_exact_match(self):
        self.assertEqual(normalize(" Speaker_1  "), "speaker_1")
        rows = MetadataBM25Index(CHUNKS).search("Speaker_1", top_k=3)
        self.assertEqual(rows[0]["chunk_id"], "c1")
        self.assertEqual(rows[0]["speaker_exact_match"], 1)
        self.assertEqual(MetadataBM25Index(CHUNKS).search("Speaker_10", top_k=3)[0]["speaker_exact_match"], 0)

    def test_unknown_and_filter(self):
        rows = MetadataBM25Index(CHUNKS).search("Unknown", meeting_id="m1", top_k=3)
        self.assertEqual(rows[0]["chunk_id"], "c2")
        self.assertTrue(all(r["meeting_id"] == "m1" for r in rows))

    def test_source_type_bonus_and_deterministic_tie(self):
        rows = MetadataBM25Index(CHUNKS).search("会议纪要", top_k=3)
        self.assertEqual(rows[0]["chunk_id"], "c3")
        tied = MetadataBM25Index([{**c, "content": ""} for c in CHUNKS]).search("absent", top_k=3)
        self.assertEqual([r["chunk_id"] for r in tied], ["c1", "c2", "c3"])

    def test_aliases_null_meeting_name_and_multiple_bonuses(self):
        idx = MetadataBM25Index(CHUNKS)
        for alias in ("transcript", "真实转录"):
            self.assertEqual(idx.search(alias, top_k=3)[0]["source_type_exact_match"], 1)
        for alias in ("minutes", "会议纪要"):
            self.assertEqual(idx.search(alias, top_k=3)[0]["source_type_exact_match"], 1)
        self.assertEqual(idx.search("Unknown", top_k=3)[0]["speaker_exact_match"], 1)
        self.assertEqual(idx.search("Unknown", top_k=3)[0]["speaker_bonus"], 1.0)
        self.assertEqual(idx.search("Meeting One", top_k=3)[0]["meeting_name_exact_match"], 1)
        self.assertEqual(idx.search("第一份纪要", top_k=3)[0]["meeting_name_exact_match"], 0)
        rows = idx.search("Speaker_1 transcript Meeting One", top_k=3)
        self.assertEqual(rows[0]["total_score"], rows[0]["content_bm25_score"] + 2.0)
        self.assertEqual(idx.search("Unknown", top_k=3)[1]["speaker_exact_match"], 0)

    def test_entry_validation_rejects_bad_fingerprint_id_scope_and_config(self):
        base = Path("eval_data/stage_two_v1")
        manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
        chunks = [json.loads(x) for x in (base / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        questions = [json.loads(x) for x in Path("annotations/stage_two_v1/questions.ai_proposed.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        config = json.loads(Path("evaluation/configs/stage_two_v1_metadata_bm25.json").read_text(encoding="utf-8"))
        validate_experiment_inputs(config, manifest, chunks, questions)
        for mutate in (lambda q: q.__setitem__("corpus_fingerprint", "0" * 64), lambda q: q["relevant_chunk_ids"].append(chunks[-1]["chunk_id"])):
            bad = copy.deepcopy(questions)
            mutate(bad[0])
            with self.assertRaises(ValueError):
                validate_experiment_inputs(config, manifest, chunks, bad)
        bad_config = copy.deepcopy(config)
        bad_config["weights"]["speaker"] = 2.0
        with self.assertRaises(ValueError):
            validate_experiment_inputs(bad_config, manifest, chunks, questions)


if __name__ == "__main__":
    unittest.main()
