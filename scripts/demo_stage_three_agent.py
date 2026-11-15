"""Offline invocation example using deterministic adapters; no model/network call."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_rag.agent import QAWorkflow


DOC = {
    "chunk_id": "demo-chunk",
    "meeting_id": "demo-meeting",
    "meeting_name": "示例会议",
    "content": "会议决定下周提交报告。",
    "source_type": "minutes",
    "speaker_id": None,
    "start_time": None,
    "end_time": None,
}


def retrieve(question, meeting_id, top_k):
    return [DOC] if meeting_id in (None, DOC["meeting_id"]) else []


def check_evidence(question, docs):
    return bool(docs), "demo checker"


def generate(question, docs):
    return {
        "answer": f"{docs[0]['content']} [{docs[0]['chunk_id']}]",
        "claims": [{"text": docs[0]["content"], "citations": [docs[0]["chunk_id"]], "semantic_support": True}],
    }


if __name__ == "__main__":
    result = QAWorkflow(
        retrieve,
        generate,
        check_evidence,
        semantic_checker=lambda question, claim, doc: True,
    ).run("行动项是什么？", "demo-meeting")
    print(result["status"], result["answer"], result["citations"])
