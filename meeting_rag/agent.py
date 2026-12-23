"""Small, provenance-first LangGraph-style QA workflow.

The workflow is deliberately independent from the production RAG service.  A
retriever and an LLM adapter are injected, which keeps tests deterministic and
prevents evaluation-only indexes from becoming a production dependency.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, TypedDict


MAX_RETRIES = 2
_CITATION_RE = re.compile(r"\[([^\[\]]+)\]")


class AgentState(TypedDict, total=False):
    question: str
    meeting_id: Optional[str]
    top_k: int
    retrieval_results: List[Dict[str, Any]]
    evidence_sufficient: bool
    evidence_partial: bool
    evidence_reason: str
    retryable: bool
    _partial_docs: List[Dict[str, Any]]
    _partial_reason: str
    _verified_partial_state: Dict[str, Any]
    _citation_retry_done: bool
    semantic_support: Dict[str, Optional[bool]]
    answer: str
    citations: List[str]
    citation_checks: List[Dict[str, Any]]
    retry_count: int
    max_retries: int
    failure_reason: Optional[str]
    status: str
    trace: List[Dict[str, Any]]
    retrieval_error: Optional[str]
    retrieval_unchanged: bool
    scope_complete: bool
    generation_error: Optional[str]
    _claims: List[Dict[str, Any]]
    _citation_passed: bool


Retriever = Callable[[str, Optional[str], int], List[Dict[str, Any]]]
EvidenceChecker = Callable[[str, List[Dict[str, Any]]], Any]
SemanticChecker = Callable[[str, Dict[str, Any], Dict[str, Any]], Optional[bool]]
Generator = Callable[[str, List[Dict[str, Any]]], Any]
CitationRepair = Callable[[str, List[Dict[str, Any]], List[Dict[str, Any]]], Dict[int, List[str]]]


def _trace(state: AgentState, node: str, **details: Any) -> None:
    state.setdefault("trace", []).append({"node": node, **details})


def _normalise_generated(value: Any) -> Dict[str, Any]:
    if isinstance(value, str):
        return {"answer": value, "claims": []}
    if not isinstance(value, dict) or not isinstance(value.get("answer"), str):
        raise ValueError("generator must return a string or {answer: str, claims: list}")
    claims = value.get("claims", [])
    if not isinstance(claims, list):
        raise ValueError("generator claims must be a list")
    return {"answer": value["answer"], "claims": claims}


def _citation_ids(answer: str) -> List[str]:
    return list(dict.fromkeys(_CITATION_RE.findall(answer)))


@dataclass
class QAWorkflow:
    retriever: Retriever
    generator: Generator
    evidence_checker: Optional[EvidenceChecker] = None
    semantic_checker: Optional[SemanticChecker] = None
    max_retries: int = MAX_RETRIES
    initial_top_k: int = 3
    citation_repair: Optional[CitationRepair] = None

    def _retrieve(self, state: AgentState) -> None:
        previous = state.get("retrieval_results", [])
        state.update(answer="", citations=[], citation_checks=[], _claims=[],
                     _citation_passed=False, semantic_support={}, generation_error=None,
                     failure_reason=None, evidence_sufficient=False, evidence_partial=False)
        attempt_k = self.initial_top_k * (state.get("retry_count", 0) + 1)
        _trace(state, "retrieve", top_k=attempt_k, meeting_id=state.get("meeting_id"))
        try:
            docs = self.retriever(state["question"], state.get("meeting_id"), attempt_k)
            if docs is None:
                raise ValueError("retriever returned None")
            if state.get("meeting_id") and any(d.get("meeting_id") != state["meeting_id"] for d in docs):
                raise ValueError("retriever violated meeting scope")
            state["retrieval_results"] = [dict(doc) for doc in docs]
            modes = sorted({d.get("retrieval_method") for d in docs if d.get("retrieval_method")})
            if modes:
                state["trace"][-1]["retrieval_mode"] = "+".join(modes)
            def signature(rows):
                return [(d.get("chunk_id"), d.get("content"), d.get("meeting_id"),
                         d.get("source_version"), d.get("chunk_index"), d.get("source_type"))
                        for d in rows]
            state["retrieval_unchanged"] = bool(previous) and signature(previous) == signature(state["retrieval_results"])
            indices = [d.get("chunk_index") for d in state["retrieval_results"]]
            state["scope_complete"] = bool(indices) and all(isinstance(i, int) and i >= 0 for i in indices) and sorted(set(indices)) == list(range(len(set(indices))))
            state["retrieval_error"] = None
        except Exception as exc:  # adapters must not bring down the request
            state["retrieval_results"] = []
            state["retrieval_error"] = f"{type(exc).__name__}: {exc}"
            state["failure_reason"] = "retrieval_error"

    def _check_evidence(self, state: AgentState) -> None:
        docs = state.get("retrieval_results", [])
        valid = all(isinstance(d.get("chunk_id"), str) and isinstance(d.get("content"), str) and d.get("content") for d in docs)
        if not docs or not valid or state.get("retrieval_error"):
            state["evidence_sufficient"] = False
            state["evidence_reason"] = "no_valid_retrieval_evidence"
            state["retryable"] = True
        elif self.evidence_checker is None:
            state["evidence_sufficient"] = False
            state["evidence_reason"] = "semantic_evidence_checker_required"
        else:
            try:
                verdict = self.evidence_checker(state["question"], docs)
                if isinstance(verdict, tuple):
                    sufficient, reason = verdict
                    support = {}
                    retryable = True
                elif isinstance(verdict, dict):
                    sufficient = verdict.get("sufficient", False)
                    state["evidence_partial"] = verdict.get("partial") is True
                    reason = verdict.get("reason", "checked_by_injected_checker")
                    support = verdict.get("semantic_support", {})
                    retryable = bool(verdict.get("retryable", True))
                else:
                    sufficient, reason = verdict, "checked_by_injected_checker"
                    support = {}
                    retryable = True
                state["evidence_sufficient"] = bool(sufficient)
                state["evidence_reason"] = str(reason)
                state["retryable"] = retryable
                if not state["evidence_sufficient"] and state.get("retrieval_unchanged"):
                    state["retryable"] = False
                    state["evidence_reason"] += "；扩大 Top-K 未增加新的有效证据，停止重复重试"
                state["semantic_support"] = {str(k): v for k, v in support.items()} if isinstance(support, dict) else {}
                if state["evidence_partial"] and not state["evidence_sufficient"]:
                    # Remember the strongest partial evidence while still expanding Top-K
                    # for the missing part of a multi-part question.
                    if len(docs) >= len(state.get("_partial_docs") or []):
                        state["_partial_docs"] = list(docs)
                        state["_partial_reason"] = state["evidence_reason"]
                    can_retry = (state["retryable"] and not state.get("retrieval_unchanged")
                                 and state.get("retry_count", 0) < self.max_retries)
                    if not can_retry:
                        state["evidence_sufficient"] = True
                elif (not state["evidence_sufficient"] and state.get("_partial_docs")
                      and (not state["retryable"] or state.get("retrieval_unchanged")
                           or state.get("retry_count", 0) >= self.max_retries)):
                    # Fall back to the previously verified partial evidence instead of abstaining.
                    state["retrieval_results"] = list(state["_partial_docs"])
                    state["evidence_sufficient"] = True
                    state["evidence_partial"] = True
                    state["evidence_reason"] = state.get("_partial_reason") or state["evidence_reason"]
                if not state["evidence_sufficient"]:
                    state["failure_reason"] = "insufficient_evidence"
            except Exception as exc:
                state["evidence_sufficient"] = False
                state["evidence_reason"] = f"evidence_checker_error: {exc}"
                state["failure_reason"] = "evidence_checker_error"
                state["retryable"] = False
        _trace(state, "evidence_check", sufficient=state["evidence_sufficient"], reason=state.get("evidence_reason"))

    def _generate(self, state: AgentState) -> None:
        if not state.get("evidence_sufficient"):
            return
        try:
            generated = _normalise_generated(self.generator(state["question"], state["retrieval_results"]))
            state["answer"] = generated["answer"]
            state["citations"] = _citation_ids(state["answer"])
            state["_claims"] = generated["claims"]  # internal, omitted from public contract below
            state["generation_error"] = None
        except Exception as exc:
            state["answer"] = ""
            state["citations"] = []
            state["_claims"] = []
            state["generation_error"] = f"{type(exc).__name__}: {exc}"
            state["failure_reason"] = "generation_error"
            state["retryable"] = False
        _trace(state, "generate", citation_count=len(state.get("citations", [])))

    def _check_citations(self, state: AgentState) -> bool:
        if not state.get("evidence_sufficient") or state.get("generation_error"):
            state["failure_reason"] = state.get("failure_reason") or "evidence_or_generation_failure"
            return False
        docs = state.get("retrieval_results", [])
        by_id = {d.get("chunk_id"): d for d in docs}
        aliases = {f"S{i}": d.get("chunk_id") for i, d in enumerate(docs, 1)}
        citations = state.get("citations", [])
        checks: List[Dict[str, Any]] = []
        all_valid = bool(citations)
        for citation in citations:
            resolved = aliases.get(citation, citation)
            valid = resolved in by_id
            checks.append({"citation": citation, "resolved_chunk_id": resolved if valid else None, "id_valid": valid})
            all_valid = all_valid and valid
        claims = state.get("_claims", [])
        claim_support_known = True
        supported_claims = []
        supported_checks = []
        if not claims:
            claim_support_known = False
        def verify_claim(claim):
            if not isinstance(claim, dict):
                return [], None, False, None
            claim_citations = claim.get("citations", [])
            if not claim_citations or not isinstance(claim_citations, list):
                return [], None, False, None
            claim_checks = []
            resolved_ids = [aliases.get(c, c) for c in claim_citations]
            valid_ids = [rid for rid in resolved_ids if rid in by_id]
            joint_semantic: Optional[bool] = None
            error: Optional[str] = None
            if len(valid_ids) > 1 and self.semantic_checker is not None:
                try:
                    joint_docs = [by_id[rid] for rid in valid_ids]
                    combined = dict(joint_docs[0])
                    combined["chunk_id"] = "+".join(valid_ids)
                    combined["content"] = "\n\n".join(d.get("content", "") for d in joint_docs)
                    if len({d.get("meeting_id") for d in joint_docs}) > 1:
                        combined["content"] = "\n\n".join(
                            f"会议 {d.get('meeting_name') or d.get('meeting_id')} (ID {d.get('meeting_id')}), "
                            f"原文片段 {d.get('chunk_id')}:\n{d.get('content', '')}" for d in joint_docs)
                        combined.update(meeting_id=None, meeting_name="多个会议", source_version=None,
                                        source_type="multiple")
                    combined["chunk_index"] = None
                    joint_semantic = self.semantic_checker(state["question"], claim, combined)
                except Exception as exc:
                    error = f"semantic_checker_error: {exc}"
                    joint_semantic = None
            claim_all_valid = True
            claim_supported = True
            for citation in claim_citations:
                resolved = aliases.get(citation, citation)
                valid = resolved in by_id
                semantic: Optional[bool] = joint_semantic if joint_semantic is not None else None
                if valid and semantic is None and self.semantic_checker is not None:
                    try:
                        semantic = self.semantic_checker(state["question"], claim, by_id[resolved])
                    except Exception as exc:
                        error = f"semantic_checker_error: {exc}"
                        semantic = None
                claim_checks.append({"citation": citation, "resolved_chunk_id": resolved if valid else None, "id_valid": valid, "semantic_support": semantic, "claim": claim.get("text")})
                claim_all_valid = claim_all_valid and valid
                if semantic is not True:
                    claim_supported = False
            text = claim.get("text")
            kept = None
            if (isinstance(text, str) and text.strip() and not _citation_ids(text)
                    and claim_checks and all(check["id_valid"] and check["semantic_support"] is True
                                             for check in claim_checks)):
                kept = (text.strip(), list(dict.fromkeys(resolved_ids)))
            return claim_checks, kept, claim_all_valid and claim_supported, error

        if len(claims) > 1 and self.semantic_checker is not None:
            with ThreadPoolExecutor(max_workers=min(4, len(claims))) as pool:
                outcomes = list(pool.map(verify_claim, claims))
        else:
            outcomes = [verify_claim(claim) for claim in claims]
        rejected = [index for index, outcome in enumerate(outcomes) if not outcome[2] and
                    isinstance(claims[index], dict) and isinstance(claims[index].get("text"), str)]
        recovered = False
        if rejected and self.citation_repair is not None:
            try:
                repairs = self.citation_repair(state["question"], [claims[index] for index in rejected], docs)
                for relative, ids in repairs.items():
                    if type(relative) is not int or not 0 <= relative < len(rejected) or not ids:
                        continue
                    index = rejected[relative]
                    outcome = verify_claim(dict(claims[index], citations=ids))
                    if outcome[2]:
                        outcomes[index] = outcome
                        recovered = True
                _trace(state, "citation_repair", action="recovered" if recovered else "no_supported_repair")
            except Exception:
                _trace(state, "citation_repair", action="unavailable")
        for claim_checks, kept, ok, error in outcomes:
            if error is not None:
                state["failure_reason"] = error
            if not claim_checks:
                claim_support_known = False
                continue
            checks.extend(claim_checks)
            all_valid = all_valid and all(check["id_valid"] for check in claim_checks)
            if not ok:
                claim_support_known = False
            if kept is not None:
                supported_claims.append(kept)
                supported_checks.extend(claim_checks)
        state["citation_checks"] = checks
        if all_valid and claim_support_known:
            state["failure_reason"] = None
            if recovered:
                state["answer"] = "\n".join(text + " " + " ".join(f"[{cid}]" for cid in ids)
                                             for text, ids in supported_claims)
                state["citations"] = _citation_ids(state["answer"])
                state["citation_checks"] = supported_checks
            if state.get("evidence_partial"):
                state["answer"] += "\n其余内容暂缺少可核对的原文依据。"
        elif supported_claims:
            partial_answer = "\n".join(text + " " + " ".join(f"[{cid}]" for cid in ids)
                                       for text, ids in supported_claims)
            partial_answer += "\n其余内容暂缺少可核对的原文依据。"
            partial_citations = _citation_ids(partial_answer)
            # Save the strongest independently verified partial answer so we never regress.
            prev_best = state.get("_verified_partial_state")
            if prev_best is None or len(supported_claims) >= prev_best["claim_count"]:
                state["_verified_partial_state"] = {
                    "claim_count": len(supported_claims),
                    "answer": partial_answer,
                    "citations": partial_citations,
                    "citation_checks": list(supported_checks),
                    "retrieval_results": list(docs),
                    "evidence_reason": state.get("evidence_reason"),
                }
            # When evidence_checker confirmed full coverage (not partial) and a claim was
            # dropped even after citation_repair, allow one retry to recover the dropped subquestion
            # before settling on a partial answer.
            if (not state.get("evidence_partial")
                    and state.get("retry_count", 0) < self.max_retries
                    and state.get("_partial_retry_done") is not True):
                state["_partial_retry_done"] = True
                state["retryable"] = True
                state["failure_reason"] = "partial_claim_dropped_retry"
                _trace(state, "citation_check", passed=False, partial=True, supported_claims=len(supported_claims))
                return False
            # A rejected claim must not suppress unrelated claims that were independently verified.
            state["answer"] = partial_answer
            state["citations"] = partial_citations
            state["citation_checks"] = supported_checks
            state["failure_reason"] = None
            _trace(state, "citation_check", passed=True, partial=True, supported_claims=len(supported_claims))
            return True
        elif str(state.get("failure_reason") or "").startswith("semantic_checker_error"):
            pass
        else:
            state["failure_reason"] = "invalid_or_missing_citation_support" if all_valid else "invalid_citation_id"
            # evidence_checker's retryable=False only means retrieval already had enough evidence;
            # it must not suppress a retry when generation/citation verification itself failed.
            if (state.get("retry_count", 0) < self.max_retries
                    and state.get("_citation_retry_done") is not True):
                state["_citation_retry_done"] = True
                state["retryable"] = True
        _trace(state, "citation_check", passed=all_valid and claim_support_known, id_valid=all_valid, semantic_support_known=claim_support_known)
        return all_valid and claim_support_known

    def run(self, question: str, meeting_id: Optional[str] = None) -> AgentState:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question must be nonempty")
        state: AgentState = {
            "question": question,
            "meeting_id": meeting_id,
            "top_k": self.initial_top_k,
            "retry_count": 0,
            "max_retries": self.max_retries,
            "status": "running",
            "failure_reason": None,
            "trace": [],
        }
        while True:
            self._retrieve(state)
            self._check_evidence(state)
            if state.get("evidence_sufficient"):
                self._generate(state)
                if self._check_citations(state):
                    state["status"] = "answered"
                    state.pop("_claims", None)
                    state.pop("_partial_docs", None)
                    state.pop("_partial_reason", None)
                    state.pop("_verified_partial_state", None)
                    state.pop("_partial_retry_done", None)
                    state.pop("_citation_retry_done", None)
                    return state
            if state["retry_count"] >= self.max_retries or not state.get("retryable", True):
                best = state.pop("_verified_partial_state", None)
                state.pop("_claims", None)
                state.pop("_partial_docs", None)
                state.pop("_partial_reason", None)
                state.pop("_partial_retry_done", None)
                state.pop("_citation_retry_done", None)
                if best is not None:
                    state["status"] = "answered"
                    state["answer"] = best["answer"]
                    state["citations"] = best["citations"]
                    state["citation_checks"] = best["citation_checks"]
                    state["retrieval_results"] = best["retrieval_results"]
                    state["evidence_reason"] = best["evidence_reason"]
                    state["failure_reason"] = None
                    _trace(state, "retry_or_abstain", action="fallback_verified_partial", retry_count=state["retry_count"])
                    return state
                state["status"] = "abstained"
                state["answer"] = "资料不足，无法基于当前证据可靠回答。"
                state["citations"] = []
                _trace(state, "retry_or_abstain", action="abstain" if state["retry_count"] >= self.max_retries else "abstain_non_retryable",
                       retry_count=state["retry_count"])
                return state
            state["retry_count"] += 1
            _trace(state, "retry_or_abstain", action="retry_expanded_top_k", retry_count=state["retry_count"])


def build_langgraph(workflow: QAWorkflow):
    """Compile the same nodes with LangGraph when the optional package exists.

    The package is intentionally optional: production callers can use
    ``QAWorkflow.run`` in installations that do not include LangGraph.
    """
    try:
        from langgraph.graph import END, StateGraph
    except ImportError as exc:
        raise RuntimeError("LangGraph is not installed; use QAWorkflow.run or install the pinned optional dependency") from exc

    graph = StateGraph(AgentState)

    def retrieve(state):
        workflow._retrieve(state)
        return state

    def evidence(state):
        workflow._check_evidence(state)
        return state

    def generate(state):
        workflow._generate(state)
        return state

    def citations(state):
        state["_citation_passed"] = workflow._check_citations(state)
        return state

    def route_evidence(state):
        return "generate" if state.get("evidence_sufficient") else "retry_or_abstain"

    def route_citations(state):
        return "done" if state.get("_citation_passed") else "retry_or_abstain"

    def retry(state):
        if not state.get("retryable", True) or state.get("retry_count", 0) >= workflow.max_retries:
            best = state.pop("_verified_partial_state", None)
            state.pop("_partial_docs", None)
            state.pop("_partial_reason", None)
            state.pop("_partial_retry_done", None)
            state.pop("_citation_retry_done", None)
            if best is not None:
                state["status"] = "answered"
                state["answer"] = best["answer"]
                state["citations"] = best["citations"]
                state["citation_checks"] = best["citation_checks"]
                state["retrieval_results"] = best["retrieval_results"]
                state["evidence_reason"] = best["evidence_reason"]
                state["failure_reason"] = None
                _trace(state, "retry_or_abstain", action="fallback_verified_partial", retry_count=state.get("retry_count", 0))
                return state
            state["status"] = "abstained"
            state["answer"] = "资料不足，无法基于当前证据可靠回答。"
            state["citations"] = []
            _trace(state, "retry_or_abstain", action="abstain", retry_count=state.get("retry_count", 0))
            return state
        state["retry_count"] = state.get("retry_count", 0) + 1
        _trace(state, "retry_or_abstain", action="retry_expanded_top_k", retry_count=state["retry_count"])
        return state

    def done(state):
        state["status"] = "answered"
        state.pop("_citation_passed", None)
        state.pop("_partial_docs", None)
        state.pop("_partial_reason", None)
        state.pop("_verified_partial_state", None)
        state.pop("_partial_retry_done", None)
        state.pop("_citation_retry_done", None)
        return state

    graph.add_node("retrieve", retrieve)
    graph.add_node("evidence_check", evidence)
    graph.add_node("generate", generate)
    graph.add_node("citation_check", citations)
    graph.add_node("retry_or_abstain", retry)
    graph.add_node("done", done)
    graph.set_entry_point("retrieve")
    graph.add_edge("retrieve", "evidence_check")
    graph.add_conditional_edges("evidence_check", route_evidence, {"generate": "generate", "retry_or_abstain": "retry_or_abstain"})
    graph.add_edge("generate", "citation_check")
    graph.add_conditional_edges("citation_check", route_citations, {"done": "done", "retry_or_abstain": "retry_or_abstain"})
    # retry_count counts retries after the initial retrieval, so two retries
    # permit three total retrieval attempts, matching QAWorkflow.run.
    graph.add_conditional_edges("retry_or_abstain", lambda s: "stop" if s.get("status") in {"abstained", "answered"} else "again", {"stop": END, "again": "retrieve"})
    graph.add_edge("done", END)
    return graph.compile()


__all__ = ["AgentState", "QAWorkflow", "MAX_RETRIES", "build_langgraph"]
