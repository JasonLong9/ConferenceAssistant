"""Deterministic replay of HUMAN claim/evidence annotations, not an LLM judge.

No keyword overlap is promoted to semantic support. Unreviewed claims are unknown.
"""
import re


def audit_claims(answer, retrieved_docs, claims):
    mapping = {f"S{i}": d for i, d in enumerate(retrieved_docs, 1)}
    results = []
    for claim in claims:
        if claim["answer_span"] not in answer:
            raise ValueError("annotated claim span is absent from frozen answer")
        citations = re.findall(r"\[(S\d+)\]", claim["answer_span"])
        if not citations:
            raise ValueError("annotated claim has no citation")
        checks = []
        for citation in citations:
            doc = mapping.get(citation)
            review = claim.get("reviews", {}).get(citation)
            valid = doc is not None
            related = supported = None
            if review is not None:
                if not valid or review["chunk_id"] != doc["chunk_id"]:
                    raise ValueError("annotation source mismatch")
                if review.get("support_quote") and review["support_quote"] not in doc["content"]:
                    raise ValueError("support quote absent from actual evidence")
                related, supported = review["relevant"], review["supports"]
                if supported and not review.get("support_quote"):
                    raise ValueError("positive human support judgment requires an exact quote")
            checks.append(dict(citation=citation, number_valid=valid,
                               evidence_relevant=related, semantic_support=supported))
        results.append(dict(claim_id=claim["id"], checks=checks))
    verdict = "pass"
    if any(not c["number_valid"] or c["semantic_support"] is False
           for r in results for c in r["checks"]):
        verdict = "fail"
    elif any(c["semantic_support"] is None for r in results for c in r["checks"]):
        verdict = "unreviewed"
    return dict(verdict=verdict, method="frozen human claim annotations", claims=results)
