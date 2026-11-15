import copy
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from meeting_rag.corpus import (CorpusError, EXPECTED, export_corpus, merge_chunks,
                                read_source, tree_hashes, validate_collection)
from scripts.prepare_eval_corpus import main


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ["meeting_rag/corpus.py", "scripts/prepare_eval_corpus.py", "meeting_rag/chunks.py",
                     "meeting_rag/vectors.py", "meeting_rag/service.py", "scripts/demo_stage_one.py",
                     "scripts/verify_real_rag.py", "docs/stage_one_llm_initial.json",
                     "tests/rag/fixtures/first_citation_mismatch.json"]:
            p = self.root/name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}", encoding="utf-8")
        self.sources = [self.root/name for name in EXPECTED]
        for source in self.sources:
            source.mkdir()
            with closing(sqlite3.connect(source/"chunks.sqlite3")) as db, db:
                db.executescript("""
                    CREATE TABLE settings(key TEXT,value TEXT);
                    CREATE TABLE meetings(meeting_id TEXT,ready_version TEXT,status TEXT);
                    CREATE TABLE chunks(chunk_id TEXT,meeting_id TEXT,meeting_name TEXT,content TEXT,
                        source_type TEXT,chunk_index INTEGER,source_version TEXT,speaker_id TEXT,
                        start_time REAL,end_time REAL,snapshot TEXT,created_at TEXT);
                """)
                db.execute("INSERT INTO settings VALUES ('embedding',?)", ("Xenova/bge-small-zh-v1.5/onnx/model_quantized.onnx-cls-v1",))
                for meeting in EXPECTED[source.name]:
                    # A failed new ingestion still exposes its previous ready snapshot.
                    db.execute("INSERT INTO meetings VALUES (?,?,'failed')", (meeting,"active-"+meeting))
                    for i in range(3):
                        db.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (meeting+str(i),meeting,"会议", "完整原文\n"+"长"*600+str(i),"minutes",i,"v1",None,None,None,"active-"+meeting,"fixed"))
                    db.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (meeting+"old",meeting,"旧", "不应导出","minutes",99,"old",None,None,None,"old","fixed"))

    def tearDown(self):
        self.tmp.cleanup()

    def export(self, out=None, verifier=None):
        return export_corpus(self.sources, out or self.root/"snapshot", self.root, self.root/"cache",
            verifier=verifier or (lambda *args: dict(dimension=512)))

    def test_both_sources_nine_rows_nulls_full_text_old_versions_excluded_and_unchanged(self):
        before = {p.name:tree_hashes(p) for p in self.sources}
        manifest = self.export()
        rows = [json.loads(line) for line in (self.root/"snapshot/chunks.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows),9)
        self.assertEqual(len({r["chunk_id"] for r in rows}),9)
        self.assertEqual({r["meeting_id"] for r in rows},set().union(*[set(v) for v in EXPECTED.values()]))
        self.assertTrue(all(len(r["content"])>600 and r["speaker_id"] is None and r["start_time"] is None for r in rows))
        self.assertTrue(all(r["source_version"]=="v1" for r in rows))
        self.assertEqual(manifest["chunk_count"],9)
        self.assertEqual(before,{p.name:tree_hashes(p) for p in self.sources})

    def test_repeat_export_identical_bytes_and_fingerprint(self):
        a=self.export()
        files=tree_hashes(self.root/"snapshot")
        b=self.export()
        self.assertEqual(a["corpus_fingerprint"],b["corpus_fingerprint"])
        self.assertEqual(files,tree_hashes(self.root/"snapshot"))
        self.export(self.root/"snapshot2")
        self.assertEqual(files,tree_hashes(self.root/"snapshot2"))

    def test_demo_missing_source_and_duplicate_source_rejected(self):
        for sources in [[self.sources[0]], [self.sources[0]]*2, self.sources+[self.root/".rag-demo"]]:
            with self.assertRaises(CorpusError):
                export_corpus(sources,self.root/"snapshot",self.root,self.root/"cache")
        self.assertFalse((self.root/"snapshot").exists())

    def test_count_difference_stops_publication(self):
        with closing(sqlite3.connect(self.sources[0]/"chunks.sqlite3")) as db, db:
            db.execute("DELETE FROM chunks WHERE chunk_id='meeting-1349390'")
        with self.assertRaisesRegex(CorpusError,"count/meeting mismatch"):
            self.export()
        self.assertFalse((self.root/"snapshot").exists())

    def test_same_id_content_or_metadata_conflict_fails(self):
        _,_,rows=read_source(self.sources[0])
        for field in ["content","speaker_id","start_time","meeting_id"]:
            changed=copy.deepcopy(rows[0])
            changed[field]="conflicting value"
            with self.assertRaisesRegex(CorpusError,field):
                merge_chunks([[rows[0]],[changed]])

    def test_source_changed_during_validation_fails_without_output(self):
        def mutate(source,*args):
            (source/"unexpected").write_text("changed")
            return {}
        with self.assertRaisesRegex(CorpusError,"source or frozen"):
            self.export(verifier=mutate)
        self.assertFalse((self.root/"snapshot").exists())

    def test_validation_failure_never_publishes(self):
        def fail(*args):
            raise CorpusError("SQLite/Chroma differences: missing ID")
        with self.assertRaisesRegex(CorpusError,"differences"):
            self.export(verifier=fail)
        self.assertFalse((self.root/"snapshot").exists())

    def test_frozen_file_change_is_detected(self):
        def mutate(*args):
            (self.root/"docs/stage_one_llm_initial.json").write_text("changed")
            return {}
        with self.assertRaisesRegex(CorpusError,"source or frozen"):
            self.export(verifier=mutate)
        self.assertFalse((self.root/"snapshot").exists())

    def test_existing_snapshot_refuses_different_content(self):
        self.export()
        (self.root/"snapshot/chunks.jsonl").write_text("changed")
        with self.assertRaisesRegex(CorpusError,"refuse overwrite"):
            self.export()

    def test_missing_valid_snapshot_is_error(self):
        with closing(sqlite3.connect(self.sources[0]/"chunks.sqlite3")) as db, db:
            db.execute("UPDATE meetings SET ready_version='missing'")
        with self.assertRaisesRegex(CorpusError,"ready snapshot has no chunks"):
            self.export()

    def test_public_api_comparison_reports_fields_and_ids(self):
        _,meetings,rows=read_source(self.sources[0])
        result=dict(ids=[r["chunk_id"] for r in rows[:3]], documents=[r["content"] for r in rows[:3]],
                    metadatas=[{k:v for k,v in r.items() if k not in ("content","created_at") and v is not None} for r in rows[:3]],
                    embeddings=[[0.0]*512]*3)
        class Collection:
            name="fake"
            metadata={"hnsw:space":"cosine"}
            configuration={}
            def get(self,**kwargs): return result
        validate_collection(Collection(),meetings[:1],rows[:3])
        result["metadatas"][0]["speaker_id"]="fabricated"
        with self.assertRaisesRegex(CorpusError,"speaker_id"):
            validate_collection(Collection(),meetings[:1],rows[:3])
        result["ids"][0]="unexpected"
        with self.assertRaisesRegex(CorpusError,"missing_ids.*extra_ids|extra_ids.*missing_ids"):
            validate_collection(Collection(),meetings[:1],rows[:3])

    def test_cli_append_preserves_both_sources(self):
        with patch("sys.argv",["export","--source",".rag-data","--source",".rag-real"]), \
             patch("scripts.prepare_eval_corpus.export_corpus",return_value=dict(corpus_fingerprint="f",chunk_count=9)) as export, \
             redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(export.call_args.args[0],[".rag-data",".rag-real"])


if __name__ == "__main__":
    unittest.main()
