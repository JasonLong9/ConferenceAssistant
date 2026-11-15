"""Archive the original failure and annotate all of its factual claims."""
import json
from pathlib import Path

from meeting_rag.citation_audit import audit_claims
from meeting_rag.service import RagService
from meeting_rag.vectors import ChromaIndex, OnnxBGEEmbedding


def main():
    initial = json.loads(Path("docs/stage_one_llm_initial.json").read_text(encoding="utf-8"))
    service = RagService(".rag-data/chunks.sqlite3", ChromaIndex(".rag-data/chroma", OnnxBGEEmbedding()))
    try:
        docs = service.search(initial["question"], "meeting-134939", 3)
    finally:
        service.close()
    mapping = {f"S{i}": d for i, d in enumerate(docs, 1)}
    for source in initial["response"]["sources"]:
        assert mapping[source["citation"]]["chunk_id"] == source["chunk_id"]
        assert mapping[source["citation"]]["content"] == source["content"]
    correct = next(d for d in docs if "### **结论与行动项**" in d["content"])
    claims = []
    specs = [
        ("科学补硒推广", "1. **科学补硒推广**：加强硒缺乏地区科普教育，推动科学补硒产品（如“小蓝猫”）应用。[S2]", "S2", False,
         "加强硒缺乏地区科普教育，推动科学补硒产品（如“小蓝猫”）应用。"),
        ("法规完善", "2. **法规完善**：持续优化保健食品法规，确保安全性与国际接轨。[S2]", "S2", False,
         "持续优化保健食品法规，确保安全性与国际接轨。"),
        ("健康政策落实", "3. **健康政策落实**：呼吁多方协作完善国民健康政策，支持“健康中国”目标实现。[S2]", "S2", False,
         "呼吁多方协作完善国民健康政策，支持“健康中国”目标实现。"),
        ("明确列为行动项", "资料中明确列出上述三项为“结论与行动项”。[S2]", "S2", False, "### **结论与行动项**"),
        ("尾段内容", "此外，[S1] 仅提及“国战略的宏观意义与行动呼吁”，未列出具体结论或行动项内容。[S1]", "S1", True,
         "国战略的宏观意义与行动呼吁。"),
    ]
    for i, (name, span, ref, supported, quote) in enumerate(specs, 1):
        expected = mapping[ref] if supported else correct
        assert quote in expected["content"]
        claims.append(dict(id=f"C{i}", name=name, answer_span=span,
            expected_support_chunk_ids=[expected["chunk_id"]], expected_support_quote=quote,
            reviews={ref: dict(chunk_id=mapping[ref]["chunk_id"], relevant=True, supports=supported,
                support_quote=quote if supported else None,
                reason="引用片段仅含参会人员、背景及部分讨论，未包含这项行动要求或行动项列表；正确证据在另一 chunk。" if not supported
                    else "已核对完整短片段，只有宏观行动呼吁尾句及整理人说明，没有具体行动项。")}))
    case = dict(case_id="first-citation-mismatch", question=initial["question"],
        frozen_answer=initial["response"]["answer"], retrieved_docs=docs,
        retrieval_record_note="Original report saved cited sources only. Full top-3 replayed from same SQLite version/BGE/query; every originally cited ID and text matched. Uncited S3 is reconstructed, not claimed to be the original complete retrieval log.",
        reference_mapping={k: d["chunk_id"] for k, d in mapping.items()}, claims=claims,
        review_scope="Human comparison against frozen evidence, not verification of medical facts or a generic automatic semantic verifier.")
    case["audit"] = audit_claims(case["frozen_answer"], docs, claims)
    assert case["audit"]["verdict"] == "fail"
    path = Path("tests/rag/fixtures/first_citation_mismatch.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Frozen 5 claims: four unsupported, one supported; all numbers valid.")


if __name__ == "__main__":
    main()
