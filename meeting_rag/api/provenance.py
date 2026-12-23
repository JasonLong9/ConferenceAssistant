"""Citation provenance location and public API result projection."""
from __future__ import annotations

from typing import Any, Dict


def locate_text_source(segments, content):
    """Locate uniquely matching indexed text in the original version's line ranges."""
    rows = [row for row in segments if row.get("line_start") is not None and row.get("text")]
    if not rows or not content:
        return None
    joined = "\n".join(row["text"] for row in rows)
    first = joined.find(content)
    if first < 0 or joined.find(content, first + 1) >= 0:
        return None
    last, offset, matching = first + len(content), 0, []
    for row in rows:
        end = offset + len(row["text"])
        if offset < last and end > first:
            matching.append(row)
        offset = end + 1
    return (matching[0]["line_start"], matching[-1].get("line_end", matching[-1]["line_start"])) if matching else None


def _public_result(state: Dict[str, Any]) -> Dict[str, Any]:
    docs = {d.get("chunk_id"): d for d in state.get("retrieval_results", [])}
    checks = state.get("citation_checks", [])
    cited_ids = []
    for check in checks:
        cid = check.get("resolved_chunk_id")
        if cid and cid in docs and cid not in cited_ids and check.get("id_valid") and check.get("semantic_support") is not False:
            cited_ids.append(cid)
    sources = []
    for cid in cited_ids:
        d = docs[cid]
        sources.append({
            "chunk_id": cid, "meeting_id": d.get("meeting_id"),
            "meeting_name": d.get("meeting_name"), "source_type": d.get("source_type"),
            "speaker_id": d.get("speaker_id"), "start_time": d.get("start_time"),
            "end_time": d.get("end_time"), "content": d.get("content"),
        })
        sources[-1].update({key: d[key] for key in ("audio_task_id", "task_id", "line_start", "line_end")
                            if d.get(key) is not None})
    claims = []
    for check in checks:
        if check.get("claim") and check.get("resolved_chunk_id"):
            claims.append({"text": check["claim"], "citation_chunk_id": check["resolved_chunk_id"],
                           "id_valid": check.get("id_valid"), "semantic_support": check.get("semantic_support")})
    reason = state.get("failure_reason")
    if reason in ("retrieval_error", "generation_error") or str(reason or "").startswith("evidence_checker_error"):
        status = "error"
    elif state.get("status") == "answered":
        status = "answered"
    else:
        status = "abstained"
    # Candidate text and citations are public only after the graph reached a
    # validated answered state.  Retrieval IDs remain useful for diagnostics,
    # but failed candidates must never be presented as an answer.
    final_answered = status == "answered" and not reason
    if not final_answered:
        cited_ids, claims, sources = [], [], []
    return {"status": status, "answer": state.get("answer", "") if final_answered else "",
            "failure_reason": reason, "evidence_reason": state.get("evidence_reason"),
            "citations": cited_ids, "claims": claims, "sources": sources,
            "retrieved_chunk_ids": [d.get("chunk_id") for d in state.get("retrieval_results", [])],
            "retry_count": state.get("retry_count", 0),
            "trace": [{"node": x.get("node"), "action": x.get("action"), "top_k": x.get("top_k"),
                       "retrieval_mode": x.get("retrieval_mode"),
                       "sufficient": x.get("sufficient")} for x in state.get("trace", [])]}
