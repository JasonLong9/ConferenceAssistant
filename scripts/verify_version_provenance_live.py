"""Check version-bound answers and edited minutes on a running formal API."""
import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--base", default="http://127.0.0.1:8090")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    load_dotenv(ROOT / ".env")
    from meeting_rag.auth import AuthStore

    if requests.get(args.base + "/app/", timeout=5).status_code != 200:
        raise RuntimeError("formal API is not available")
    auth = AuthStore(os.environ["CONFERENCE_MYSQL_DSN"], os.environ["CONFERENCE_JWT_SECRET"])
    suffix = secrets.token_hex(4)
    username, password = "p0-review-" + suffix, secrets.token_urlsafe(32)
    meeting = "P0版本审查模拟-" + suffix
    auth.set_user(username, password, ["operator"], [])
    session = requests.Session()
    report = {"meeting_id": meeting, "versions": [], "checks": {}}

    def save():
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")

    def call(method, route, **kwargs):
        start = time.perf_counter()
        response = session.request(method, args.base + route, timeout=120, **kwargs)
        response.raise_for_status()
        return response.json(), round(time.perf_counter() - start, 3)

    def upload(text, label):
        start = time.perf_counter()
        submitted, _ = call("POST", "/api/process/upload", data={"meeting_id": meeting},
                            files={"file": (label + ".txt", text.encode("utf-8"))})
        task = submitted["task_id"]
        while time.perf_counter() - start < 180:
            state, _ = call("GET", f"/api/process/tasks/{task}")
            if state["status"] == "failed" or state.get("index_status") == "failed":
                raise RuntimeError("version processing failed")
            if state["status"] == "succeeded" and state.get("index_status") == "ready":
                result, _ = call("GET", f"/api/process/tasks/{task}/result")
                row = {"label": label, "task_id": task, "seconds": round(time.perf_counter() - start, 3),
                       "result": result}
                report["versions"].append(row)
                save()
                return row
            time.sleep(.6)
        raise TimeoutError("version indexing timeout")

    def ask(label, row, expected, forbidden, *, latest=False):
        fields = {"meeting_id": meeting, "question": "会议作出了哪些决定？"}
        if not latest:
            fields["task_id"] = row["task_id"]
        answer, seconds = call("POST", "/api/agent/ask", json=fields)
        sources = answer.get("sources", [])
        passed = (answer["status"] == "answered" and expected in answer["answer"] and
                  all(term not in answer["answer"] for term in forbidden) and bool(sources) and
                  all(source.get("task_id") == row["task_id"] and source.get("line_start") is not None
                      and source["content"] in row["result"]["transcript"] for source in sources))
        report["checks"][label] = {"pass": passed, "seconds": seconds, "answer": answer}
        save()

    try:
        login, report["login_seconds"] = call("POST", "/api/auth/login", json={"username": username, "password": password})
        session.headers["Authorization"] = "Bearer " + login["access_token"]
        old = upload("馆长：会议正式决定试开放期间仅开放一楼，其他楼层暂不开放。", "old")
        new = upload("馆长：会议正式决定试开放期间仅开放三楼，其他楼层暂不开放。", "new")
        ask("old_version", old, "一楼", ("三楼", "四楼"))
        ask("new_version", new, "三楼", ("一楼", "四楼"))
        changed, _ = call("PUT", f"/api/process/tasks/{new['task_id']}/minutes", json={
            "minutes": {"决定": [{"text": "会议确定全面开放四楼。", "segments": [0]}]}})
        changed_note = changed["minutes"]["决定"][0]
        report["checks"]["edited_note"] = {"pass": changed_note.get("manual") is True and not changed_note.get("segments"),
                                             "note": changed_note}
        ask("edited_version", new, "三楼", ("一楼", "四楼"))
        ask("latest_after_edit", new, "三楼", ("一楼", "四楼"), latest=True)
        old_history, _ = call("GET", "/api/agent/history", params={"meeting_id": meeting, "task_id": old["task_id"]})
        report["checks"]["history_isolated"] = {"pass": bool(old_history["turns"]) and
            all(turn.get("task_id") == old["task_id"] for turn in old_history["turns"])}
        wrong = session.post(args.base + "/api/agent/ask", json={"meeting_id": meeting + "-unrelated",
            "task_id": old["task_id"], "question": "会议作出了哪些决定？"}, timeout=15)
        report["checks"]["wrong_meeting"] = {"pass": wrong.status_code == 404, "status": wrong.status_code}
        save()
        print({name: check["pass"] for name, check in report["checks"].items()}, flush=True)
        if not all(check["pass"] for check in report["checks"].values()):
            raise RuntimeError("one or more provenance checks failed; see local report")
    finally:
        save()
        auth.disable(username)
        session.close()


if __name__ == "__main__":
    main()
