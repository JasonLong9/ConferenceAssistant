import copy
import json
import unittest
from pathlib import Path

from meeting_rag.citation_audit import audit_claims
from meeting_rag.service import RagService


class CitationRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = json.loads((Path(__file__).parent / "fixtures/first_citation_mismatch.json").read_text(encoding="utf-8"))

    def test_old_number_validator_accepts_but_claim_audit_rejects(self):
        # Exercise the existing answer path with fixed retrieved evidence/model output.
        service = object.__new__(RagService)
        service.search = lambda *args: self.case["retrieved_docs"]
        result = service.answer(self.case["question"], generator=lambda q, e: self.case["frozen_answer"])
        self.assertEqual(result["answer"], self.case["frozen_answer"])
        audit = audit_claims(result["answer"], self.case["retrieved_docs"], self.case["claims"])
        self.assertEqual(audit["verdict"], "fail")
        checks = [r["checks"][0] for r in audit["claims"]]
        self.assertTrue(all(c["number_valid"] and c["evidence_relevant"] for c in checks))
        self.assertEqual([c["semantic_support"] for c in checks], [False, False, False, False, True])

    def test_expected_support_quotes_exist_in_different_evidence(self):
        docs = {d["chunk_id"]: d for d in self.case["retrieved_docs"]}
        for claim in self.case["claims"]:
            for chunk_id in claim["expected_support_chunk_ids"]:
                self.assertIn(claim["expected_support_quote"], docs[chunk_id]["content"])

    def test_unreviewed_is_not_supported(self):
        claims = copy.deepcopy(self.case["claims"])
        for claim in claims:
            claim["reviews"] = {}
        result = audit_claims(self.case["frozen_answer"], self.case["retrieved_docs"], claims)
        self.assertEqual(result["verdict"], "unreviewed")
        self.assertIsNone(result["claims"][0]["checks"][0]["semantic_support"])

    def test_reject_annotation_drift(self):
        claims = copy.deepcopy(self.case["claims"])
        claims[-1]["reviews"]["S1"]["support_quote"] = "并不存在的证据"
        with self.assertRaises(ValueError):
            audit_claims(self.case["frozen_answer"], self.case["retrieved_docs"], claims)

    def test_invalid_number_is_distinct_from_unknown_semantics(self):
        claim = dict(id="invalid", answer_span="主张[S99]", reviews={})
        result = audit_claims("主张[S99]", self.case["retrieved_docs"], [claim])
        self.assertFalse(result["claims"][0]["checks"][0]["number_valid"])
        self.assertIsNone(result["claims"][0]["checks"][0]["semantic_support"])
        self.assertEqual(result["verdict"], "fail")
