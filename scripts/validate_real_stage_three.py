"""Small real-service validation suite; credentials absent => explicit blocked records.

Existing production indexes are copied to a temporary directory, not rebuilt.
No offline evaluation index is used. Detailed records stay in the chosen local file.
"""
import argparse
import hashlib
import json
import importlib.metadata
import os
import shutil
import sys
import tempfile
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from meeting_rag.real_agent import DeepSeekJSON, build_real_graph, open_production_service


def hashes():
    paths = [Path("eval_data/stage_two_v1/manifest.json"), Path("eval_data/stage_two_v1/chunks.jsonl"),
             Path("annotations/stage_two_v1/questions.draft.jsonl"),
             Path("annotations/stage_two_v1/questions.ai_proposed.jsonl"),
             Path("tests/rag/fixtures/first_citation_mismatch.json")]
    for root in (".rag-real", ".rag-data"):
        paths.extend(p for p in Path(root).rglob("*") if p.is_file())
    return {p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = Path(args.output)
    if output.exists():
        raise FileExistsError("refusing to overwrite validation record")
    questions = [json.loads(x) for x in Path("annotations/stage_two_v1/questions.ai_proposed.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    selected = [q for q in questions if q["id"] in ("Q01", "Q02", "Q04", "Q07", "Q08", "Q09", "Q10")]
    before = hashes()
    from dotenv import load_dotenv
    load_dotenv(Path(".env"))
    try:
        configured = DeepSeekJSON()
    except RuntimeError:
        configured = None
    record = {"started_at": datetime.now(timezone.utc).isoformat(), "execution_path": "compiled LangGraph when credentials and retrieval are available",
              "credential_present": configured is not None, "cases": [], "protected_before": before}
    record["command"] = [sys.executable] + sys.argv
    record["model"] = {"name": configured.model if configured else None, "temperature": 0, "timeout_seconds": configured.timeout if configured else None,
                       "calls_completed": 0 if not record["credential_present"] else None}
    record["code_sha256"] = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in
        [Path("meeting_rag/agent.py"), Path("meeting_rag/real_agent.py"), Path(__file__)]}
    record["langgraph_version"] = importlib.metadata.version("langgraph")
    # Chroma retains Windows mmap handles until process exit. Retain the
    # disposable copy and record its path instead of failing during cleanup.
    temporary_path = tempfile.mkdtemp(prefix="conference-stage-three-")
    record["temporary_production_copy"] = temporary_path
    with nullcontext(temporary_path) as temporary:
        for directory in (".rag-real", ".rag-data"):
            service = None
            error = None
            try:
                copied = Path(temporary) / directory
                shutil.copytree(directory, copied)
                service = open_production_service(str(copied))
            except Exception as exc:
                error = type(exc).__name__ + ": " + str(exc)
            try:
                for q in selected:
                    if (q["meeting_id"] == "real-arbitration-excerpt") != (directory == ".rag-real"):
                        continue
                    case = {"question_id": q["id"], "question": q["question"], "meeting_id": q["meeting_id"],
                            "production_index_source": directory, "expected_behavior": q["expected_behavior"],
                            "expected_chunk_ids": q["relevant_chunk_ids"], "expected_annotation_status": q["annotation_status"],
                            "human_outcome_review": "pending", "actual_answer": None, "citations": [],
                            "model_semantic_checks": [], "retry_count": None, "trace": []}
                    if error:
                        case.update(status="blocked_retrieval", failure_reason=error, retrieved=[])
                    else:
                        try:
                            docs = service.search(q["question"], q["meeting_id"], 3)
                            case["retrieved"] = docs
                            if not record["credential_present"]:
                                case.update(status="blocked_llm", failure_reason="model credentials not configured")
                            else:
                                graph = build_real_graph(service, configured)
                                state = graph.invoke({"question": q["question"], "meeting_id": q["meeting_id"],
                                                      "retry_count": 0, "status": "running", "trace": []},
                                                     config={"recursion_limit": 40})
                                case.update(status=state.get("status"), actual_answer=state.get("answer"),
                                            citations=state.get("citations", []), retrieved=state.get("retrieval_results", []),
                                            model_semantic_checks=state.get("citation_checks", []),
                                            evidence_reason=state.get("evidence_reason"), retry_count=state.get("retry_count"),
                                            trace=state.get("trace"), failure_reason=state.get("failure_reason"))
                        except Exception as exc:
                            case.update(status="error", failure_reason=type(exc).__name__ + ": " + str(exc))
                    record["cases"].append(case)
            finally:
                if service is not None:
                    service.close()
    record["protected_after"] = hashes()
    record["protected_unchanged"] = before == record["protected_after"]
    record["finished_at"] = datetime.now(timezone.utc).isoformat()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 阶段三 B 小规模验证记录", "", "数据来自现有生产 RagService 索引的临时副本；未使用离线评测索引。",
             "", "既有问题/证据的人工审核与本轮模型输出验收分开：本轮所有输出仍待人工复核。",
             "纪要身份和相互独立性未核实；会议过滤验证只代表 meeting_id 数据边界，不代表真实会议身份核验。",
             "", "| 题目 | 索引 | 实际检索顺序（ID 前缀） | 状态 |", "| --- | --- | --- | --- |"]
    for case in record["cases"]:
        ranks = ", ".join(d["chunk_id"][:8] for d in case.get("retrieved", []))
        lines.append(f"| {case['question_id']} | {case['production_index_source']} | {ranks} | {case['status']} |")
    for case in record["cases"]:
        lines += ["", f"## {case['question_id']}", "", case["question"], "",
                  f"范围：`{case['meeting_id']}`；预期：`{case['expected_behavior']}`；原标注：`{case['expected_annotation_status']}`。",
                  "", "预期证据：" + (", ".join(case["expected_chunk_ids"]) or "无；当前片段不提供完整姓名，不作现实世界绝对判断"),
                  "", "失败/阻塞原因：" + str(case.get("failure_reason")),
                  "", "回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。"]
    lines += ["", f"保护文件与生产源索引前后 SHA256 一致：{record['protected_unchanged']}。具体哈希见 JSON。",
              "", "本次未检验跨两个生产目录的联合全局检索；本次有 meeting_id 的检索范围验证不等于验证了其他会议不污染全局结果。",
              "", "临时索引副本保留至进程结束后人工清理，路径记录在 JSON 中。"]
    output.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "protected_unchanged": record["protected_unchanged"],
                      "cases": [{"id": c["question_id"], "status": c["status"], "failure_reason": c.get("failure_reason")} for c in record["cases"]]}, ensure_ascii=True))


if __name__ == "__main__":
    main()
