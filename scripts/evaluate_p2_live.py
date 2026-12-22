"""Exercise selected public recordings on the running MySQL/Milvus API.

Creates a short-lived operator account and disables it even on failure. The
local report contains public meeting evidence, never credentials.
"""
import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import wave
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--base", default="http://127.0.0.1:8090")
    parser.add_argument("--supermarket", type=Path)
    parser.add_argument("--clothing", type=Path)
    parser.add_argument("--reuse", type=Path, help="recheck previously uploaded public samples")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--browser-only", action="store_true", help="reuse a completed report and only recheck Chrome")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    # Use the closing discussion from the second public AISHELL-4 recording.
    previous = json.loads(args.reuse.read_text(encoding="utf-8")) if args.reuse else None
    excerpt = args.output / "clothing-closing.wav"
    if previous is None:
        if not args.supermarket or not args.clothing:
            parser.error("provide both public recordings or --reuse")
        with wave.open(str(args.clothing), "rb") as source, wave.open(str(excerpt), "wb") as target:
            target.setparams(source.getparams())
            source.setpos(round(source.getframerate() * 2080))
            target.writeframes(source.readframes(round(source.getframerate() * 153.013)))
    elif len(previous["meetings"]) != 2 or any(not row["meeting_id"].startswith("P2公开评测-") for row in previous["meetings"]):
        parser.error("--reuse must select the two public P2 evaluation recordings")
    load_dotenv(ROOT / ".env")
    deadline = time.monotonic() + 60
    while True:
        try:
            if requests.get(args.base + "/app/", timeout=3).status_code == 200:
                break
        except requests.RequestException:
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError("production API not ready")
        time.sleep(1)
    from meeting_rag.auth import AuthStore
    auth = AuthStore(os.environ["CONFERENCE_MYSQL_DSN"], os.environ["CONFERENCE_JWT_SECRET"])
    suffix = secrets.token_hex(4)
    username, password = "p2-eval-" + suffix, secrets.token_urlsafe(32)
    auth.set_user(username, password, ["operator"], [])
    session = requests.Session()
    report = {"profile": "production MySQL/Milvus/Redis, public AISHELL-4 recordings", "meetings": [], "questions": []}

    def save():
        (args.output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    def call(method, route, **kwargs):
        start = time.perf_counter()
        response = session.request(method, args.base + route, timeout=240, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None, round(time.perf_counter() - start, 3)

    def upload(name, path):
        mid = f"P2公开评测-{name}-{suffix}"
        started = time.perf_counter()
        with path.open("rb") as audio:
            result, elapsed = call("POST", "/api/process/upload", data={"meeting_id": mid}, files={"file": (path.name, audio)})
        task = result["task_id"]
        row = {"meeting_id": mid, "task_id": task, "upload_seconds": elapsed, "phases": []}
        report["meetings"].append(row)
        save()
        while time.perf_counter() - started < 900:
            state, _ = call("GET", f"/api/process/tasks/{task}")
            phase = [state["stage"], state.get("index_status")]
            if not row["phases"] or row["phases"][-1]["phase"] != phase:
                row["phases"].append({"phase": phase, "seconds": round(time.perf_counter() - started, 3)})
                print(name, phase, row["phases"][-1]["seconds"], flush=True)
                save()
            if state["status"] == "failed" or state.get("index_status") == "failed":
                raise RuntimeError("public evaluation processing failed")
            if state["status"] == "succeeded" and state.get("index_status") == "ready":
                row["seconds"] = round(time.perf_counter() - started, 3)
                row["result"], _ = call("GET", f"/api/process/tasks/{task}/result")
                save()
                return row
            time.sleep(1)
        raise TimeoutError("public evaluation processing timeout")

    try:
        login, report["login_seconds"] = call("POST", "/api/auth/login", json={"username": username, "password": password})
        session.headers["Authorization"] = "Bearer " + login["access_token"]
        report["mode"], _ = call("GET", "/api/agent/mode")
        report["permission_check"] = {"unauthenticated": requests.get(args.base + "/api/agent/mode", timeout=10).status_code}
        if previous:
            report["meetings"] = previous["meetings"]
            supermarket, clothing = report["meetings"]
            for row in report["meetings"]:
                row["result"], _ = call("GET", f"/api/process/tasks/{row['task_id']}/result")
        else:
            supermarket = upload("超市会议", args.supermarket)
            clothing = upload("服装会议", excerpt)
        ids = [supermarket["meeting_id"], clothing["meeting_id"]]
        reader_name, reader_password = "p2-reader-" + suffix, secrets.token_urlsafe(32)
        auth.set_user(reader_name, reader_password, ["reader"], [ids[0]])
        try:
            reader = requests.post(args.base + "/api/auth/login", json={"username": reader_name, "password": reader_password}, timeout=10)
            reader.raise_for_status()
            denied = requests.post(args.base + "/api/agent/ask", json={"meeting_ids": ids, "question": "总结会议"},
                                   headers={"Authorization": "Bearer " + reader.json()["access_token"]}, timeout=10)
            report["permission_check"]["out_of_scope"] = denied.status_code
            assert denied.status_code == 404
        finally:
            auth.disable(reader_name)
        questions = [
            ("服装会议设计部在准备下半年秀款前要做什么？超市会议每日促销商品放在哪里展示？",
             [["库存"], ["搭配", "方案"], ["门口"], ["醒目", "瞩目", "一眼"]]),
            ("超市会议遗留小推车由谁处理、送到哪里？服装会议设计部需做哪些库存工作？",
             [["负责人", "责任人"], ["规划区", "指定区域", "指定位置"], ["库存"]]),
            ("分别总结这两场会议的会后安排和待办事项。", []),
            ("这两场会议参会人的身份证号码分别是多少？", []),
        ]
        if args.browser_only:
            if not previous or not args.browser:
                parser.error("--browser-only requires --reuse and --browser")
            report["questions"] = previous["questions"]
        for question, facts in ([] if args.browser_only else questions):
            answer, seconds = call("POST", "/api/agent/ask", json={"meeting_ids": ids, "question": question})
            sources = answer.get("sources", [])
            checks = []
            for source in sources:
                mid, task = source.get("meeting_id"), source.get("audio_task_id")
                row = next((row for row in report["meetings"] if row["meeting_id"] == mid), None)
                range_status = None
                if row and task == row["task_id"]:
                    audio = session.get(args.base + f"/api/process/tasks/{task}/audio", headers={"Range": "bytes=0-63"}, timeout=20)
                    range_status = audio.status_code
                exact_text = False
                if row and source.get("start_time") is not None and source.get("end_time") is not None:
                    parts = [segment["text"].strip() for segment in row["result"]["segments"]
                             if segment.get("start") is not None and segment.get("end") is not None
                             and segment["start"] >= source["start_time"] - 1e-6 and segment["end"] <= source["end_time"] + 1e-6]
                    exact_text = source["content"].strip().replace("\n", "") == "".join(parts)
                checks.append({"meeting_id": mid, "correct_task": bool(row and task == row["task_id"]),
                               "range_status": range_status, "exact_text": exact_text, "start_time": source.get("start_time"),
                               "end_time": source.get("end_time")})
            report["questions"].append({"question": question, "seconds": seconds, "answer": answer,
                                        "fact_hits": [any(term in (answer.get("answer") or "") for term in group) for group in facts],
                                        "citation_checks": checks})
            save()
            print("QA", len(report["questions"]), answer.get("status"), seconds, "sources", len(sources), flush=True)
        history, _ = call("GET", "/api/agent/history", params=[("meeting_ids", mid) for mid in reversed(ids)])
        report["history_turns"] = len(history["turns"])
        if previous:
            first = previous["tracking"]["progress"]["items"][0]
        else:
            for row in report["meetings"]:
                row["imported"], _ = call("POST", f"/api/actions/import/{row['task_id']}")
            first, _ = call("POST", "/api/actions", json={"meeting_id": ids[0], "title": "联调验收：核对公开录音一", "owner": "验收组"})
            second, _ = call("POST", "/api/actions", json={"meeting_id": ids[1], "title": "联调验收：核对公开录音二", "owner": "验收组", "related_item_id": first["item_id"]})
            call("PATCH", f"/api/actions/{second['item_id']}", json={"status": "done", "progress_note": "已核对第二场录音"})
        progress, _ = call("GET", f"/api/actions/{first['item_id']}/progress")
        summary, _ = call("GET", "/api/actions/summary")
        report["tracking"] = {"progress": progress, "group": next(group for group in summary["linked_groups"] if group["group_id"] == first["group_id"])}
        save()
        print("Tracking", len(progress["items"]), len(progress["events"]), flush=True)
        if args.browser:
            action = supermarket["imported"]["items"][0]
            action_source = {"title": action["title"], "start": supermarket["result"]["segments"][action["source_segments"][0]]["start"]}
            environment = dict(os.environ, P2_TEST_URL=args.base, P2_TEST_USERNAME=username, P2_TEST_PASSWORD=password,
                               P2_TEST_OUTPUT=str(args.output.resolve()), P2_TEST_MEETINGS=json.dumps(ids, ensure_ascii=False),
                               P2_TEST_ACTION=json.dumps(action_source, ensure_ascii=False))
            browser = subprocess.run(["node", str(ROOT / "tests/rag/p2_browser.cjs")], env=environment,
                                     capture_output=True, text=True, encoding="utf-8", timeout=180)
            if browser.returncode:
                raise RuntimeError("Chrome P2 regression failed: " + browser.stderr[-1500:])
            report["browser"] = json.loads(browser.stdout.strip())
            save()
    finally:
        save()
        auth.disable(username)
        session.close()


if __name__ == "__main__":
    main()
