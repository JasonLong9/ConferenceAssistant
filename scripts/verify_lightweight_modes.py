"""HTTP smoke for the actual Demo and Lite Compose services."""
import argparse
import time
import uuid

import requests


def wait_ready(base):
    for _ in range(60):
        try:
            response = requests.get(base + "/api/agent/mode", timeout=3)
            response.raise_for_status()
            assert requests.get(base + "/app/", timeout=3).status_code == 200
            return response.json()
        except requests.RequestException:
            time.sleep(2)
    raise RuntimeError(f"service unavailable: {base}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", default="http://127.0.0.1:8090")
    parser.add_argument("--lite", default="http://127.0.0.1:8091")
    args = parser.parse_args()
    assert wait_ready(args.demo)["mock"]
    assert wait_ready(args.lite)["mode"] == "lite"
    demo = requests.get(args.demo + "/api/agent/meetings/page", timeout=10).json()
    assert len(demo["meetings"]) >= 3
    answer = requests.post(args.demo + "/api/agent/ask", json={"meeting_id": "demo-harbor-1", "question": "预算是多少？"}, timeout=10).json()
    assert answer["status"] == "answered" and answer["sources"][0]["line_start"] == 1
    assert requests.post(args.demo + "/api/agent/ask", json={"meeting_id": "demo-harbor-1", "question": "身份证号码"}, timeout=10).json()["status"] == "abstained"
    mid = "lite-smoke-" + uuid.uuid4().hex
    uploaded = requests.post(args.lite + "/api/process/upload", data={"meeting_id": mid},
                             files={"file": ("test.txt", "项目预算120万元，周五提交验收方案。".encode())}, timeout=10)
    uploaded.raise_for_status()
    task = uploaded.json()["task_id"]
    for _ in range(60):
        page = requests.get(args.lite + "/api/agent/meetings/page", params={"q": mid}, timeout=10).json()
        if page["meetings"]:
            break
        time.sleep(2)
    else:
        raise RuntimeError("Lite worker did not index the document")
    result = requests.get(args.lite + f"/api/process/tasks/{task}/result", timeout=10)
    result.raise_for_status()
    answer = requests.post(args.lite + "/api/agent/ask", json={"meeting_id": mid, "question": "预算120万元"}, timeout=10).json()
    assert answer["status"] == "answered" and "120万元" in answer["answer"]
    assert any(s.get("line_start") == 1 for s in answer["sources"])
    print("Demo frontend, examples, citations and abstention; Lite upload, indexing and cited retrieval passed.")


if __name__ == "__main__":
    main()
