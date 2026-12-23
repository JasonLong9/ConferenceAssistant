"""Adaptive RAG policy: complexity classification, confidence scoring, and cost-aware gating.

Combines question complexity, entity/subquestion coverage, and score margin
to decide retrieval depth (dynamic top_k) and whether to incur ONNX reranker
latency/cost. Keeps the policy deterministic, inspectable, and zero-LLM-call.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from ..bm25 import tokenize

_TEMPORAL_RE = re.compile(r"冲突|矛盾|演变|演进|变更|变化|改变|调整|替代|最新|最终|历次|演变链|之前|之后|最初|后来")
_COMPARISON_RE = re.compile(r"不同|区别|差异|对比|比较|是否.*同一个|是否.*属于|分别|各自")
_MULTIPART_RE = re.compile(r"以及|另外|同时|还要|哪些|哪几|分别|各自|[？?].+[？?]")
_REFUSAL_HINT_RE = re.compile(r"身份证|手机号|银行卡|住址|密码|私密|年终奖比例|净利润")
_STOP_TERMS = frozenset({
    "什么", "哪些", "哪个", "多少", "怎么", "如何", "是否", "有没有", "请问", "一下",
    "会议", "这次", "本次", "这场", "这些", "那些", "关于", "对于", "分别", "各自",
    "以及", "另外", "同时", "之后", "之前", "最终", "最新", "需要", "应该", "可以",
})


@dataclass(frozen=True)
class AdaptivePlan:
    complexity: str
    mode: str
    top_k: int
    trigger_rerank: bool
    confidence: Optional[float]
    coverage: Optional[float]
    reason: str


def classify_complexity(question: str, *, selected_meeting_count: int = 1) -> str:
    q = (question or "").strip()
    if _REFUSAL_HINT_RE.search(q) and not re.search(r"另外|以及|同时", q):
        return "refusal_probe"
    if _TEMPORAL_RE.search(q) and (selected_meeting_count > 1 or re.search(r"冲突|变更|演进|历次", q)):
        return "temporal_evolution"
    if _COMPARISON_RE.search(q) and selected_meeting_count > 1:
        return "comparison"
    if _MULTIPART_RE.search(q) or len(re.findall(r"[，,；;？?]", q)) >= 2:
        return "multi_part"
    return "simple_fact"


def _query_keywords(question: str) -> set[str]:
    terms = set()
    for tok in tokenize(question or ""):
        if len(tok) < 2 or tok in _STOP_TERMS or tok.isdigit():
            continue
        # For long contiguous CJK runs, use 2-char bigrams so word order
        # differences ("内政部修法" vs "修法由内政部") do not penalize coverage.
        if len(tok) > 2 and all("\u4e00" <= ch <= "\u9fff" for ch in tok):
            continue
        terms.add(tok)
    return terms


def entity_coverage(question: str, docs: Sequence[Dict[str, Any]]) -> float:
    """Fraction of meaningful query terms (t2s-folded) appearing in retrieved docs."""
    keywords = _query_keywords(question)
    if not keywords:
        return 1.0 if docs else 0.0
    if not docs:
        return 0.0
    doc_text = "".join(d.get("content") or "" for d in docs)
    doc_terms = set(tokenize(doc_text))
    hits = sum(1 for kw in keywords if kw in doc_terms)
    return round(hits / len(keywords), 4)


def estimate_confidence(question: str, docs: Sequence[Dict[str, Any]], *, selected_meeting_count: int = 1) -> float:
    """Compute a bounded [0, 1] retrieval confidence estimate from coverage & score margin."""
    if not docs:
        return 0.0
    cov = entity_coverage(question, docs)
    scores = [float(d["score"]) for d in docs if isinstance(d.get("score"), (int, float))]
    if len(scores) >= 2:
        top1, top2 = scores[0], scores[1]
        # Higher gap between top-1 and top-2 suggests sharper discrimination.
        # (For cosine_distance smaller is better, for RRF/BM25 larger is better.)
        stype = str(docs[0].get("score_type") or "")
        gap = (top2 - top1) if "distance" in stype else (top1 - top2)
        margin_norm = min(1.0, max(0.0, gap / max(abs(top1), 0.02)))
    else:
        margin_norm = 0.5
    meeting_factor = 1.0
    if selected_meeting_count > 1:
        seen_meetings = len({d.get("meeting_id") for d in docs if d.get("meeting_id")})
        target = min(selected_meeting_count, 3)
        meeting_factor = min(1.0, seen_meetings / max(1, target))
    return round(0.55 * cov + 0.25 * margin_norm + 0.20 * meeting_factor, 4)


def plan_retrieval(
    question: str,
    *,
    initial_top_k: int = 3,
    top_k: Optional[int] = None,
    selected_meeting_count: int = 1,
    retry_count: int = 0,
    previous_docs: Optional[Sequence[Dict[str, Any]]] = None,
    has_reranker: bool = False,
    confidence_threshold: float = 0.55,
) -> AdaptivePlan:
    """Decide retrieval mode and dynamic top_k based on complexity, confidence, and cost."""
    complexity = classify_complexity(question, selected_meeting_count=selected_meeting_count)
    base_k = top_k if top_k is not None else initial_top_k
    cov = entity_coverage(question, previous_docs) if previous_docs is not None else None
    conf = estimate_confidence(question, previous_docs, selected_meeting_count=selected_meeting_count) if previous_docs is not None else None

    if complexity == "refusal_probe":
        chosen_k = max(2, min(base_k, initial_top_k))
        return AdaptivePlan(complexity, "hybrid", chosen_k, False, conf, cov, "refusal_probe_fast_hybrid")

    if retry_count > 0 or (base_k > initial_top_k):
        # Escalate to rerank on retry when available (preserves existing adaptive contract).
        boost = 2 if complexity in ("multi_part", "comparison", "temporal_evolution") else 0
        chosen_k = min(12, base_k + boost)
        if has_reranker:
            return AdaptivePlan(complexity, "rerank", chosen_k, True, conf, cov, "retry_escalate_rerank")
        return AdaptivePlan(complexity, "hybrid", chosen_k, False, conf, cov, "retry_expand_hybrid_no_reranker")

    if complexity in ("comparison", "temporal_evolution"):
        chosen_k = max(base_k, initial_top_k + 1)
        # Check prior docs confidence when available; default first pass to hybrid
        # to keep cost low unless confidence is explicitly weak.
        if has_reranker and conf is not None and conf < confidence_threshold:
            return AdaptivePlan(complexity, "rerank", chosen_k, True, conf, cov, "low_confidence_rerank")
        return AdaptivePlan(complexity, "hybrid", chosen_k, False, conf, cov, "complex_first_pass_hybrid")

    if complexity == "multi_part":
        chosen_k = max(base_k, initial_top_k + 1)
        if has_reranker and conf is not None and conf < confidence_threshold:
            return AdaptivePlan(complexity, "rerank", chosen_k, True, conf, cov, "multipart_low_confidence_rerank")
        return AdaptivePlan(complexity, "hybrid", chosen_k, False, conf, cov, "multipart_dynamic_topk_hybrid")

    return AdaptivePlan(complexity, "hybrid", base_k, False, conf, cov, "simple_fact_fast_hybrid")
