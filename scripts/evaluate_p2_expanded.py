"""Frozen multi-meeting questions and public human-reference ASR benchmark."""
import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from opencc import OpenCC

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.evaluate_p0_live import cer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--prepared", type=Path, required=True)
    parser.add_argument("--reuse", type=Path, help="reuse the previously uploaded controlled meetings")
    parser.add_argument("--audio", choices=("blind", "hints", "reuse"), default="blind")
    parser.add_argument("--asr-only", action="store_true")
    parser.add_argument("--public-qa", action="store_true", help="only run questions that include public audio")
    parser.add_argument("--tracking", action="store_true", help="verify status history on controlled meeting tasks")
    parser.add_argument("--browser-only", action="store_true", help="recheck Chrome against a completed tracking report")
    parser.add_argument("--base", default="http://127.0.0.1:8090")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((ROOT / "eval_data/p2_expanded_meetings.json").read_text("utf-8"))
    prepared = json.loads(args.prepared.read_text("utf-8"))
    previous = json.loads(args.reuse.read_text("utf-8")) if args.reuse else None
    if args.audio == "reuse" and not previous:
        parser.error("--audio reuse requires --reuse")
    if args.browser_only and (not previous or not previous.get("tracking")):
        parser.error("--browser-only requires a completed --reuse tracking report")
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
    auth = AuthStore(os.environ["CONFERENCE_MYSQL_DSN"], os.environ["CONFERENCE_JWT_SECRET"], ttl=3600)
    suffix = secrets.token_hex(4)
    username, password = "p2-expand-" + suffix, secrets.token_urlsafe(32)
    auth.set_user(username, password, ["operator"], [])
    session = requests.Session()
    report = {"audio_mode": args.audio, "meetings": {}, "questions": []}
    if previous and previous.get("tracking") and not args.tracking:
        report["tracking"] = previous["tracking"]
    simplify = OpenCC("t2s")

    def norm(text):
        return "".join(c for c in simplify.convert(text).casefold() if c.isalnum())

    def save():
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")

    def call(method, route, **kwargs):
        start = time.perf_counter()
        response = session.request(method, args.base + route, timeout=240, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None, round(time.perf_counter() - start, 3)

    def upload(item, file, hints=None):
        name = item["id"]
        mid = f"P2扩展评测-{name}-{suffix}"
        started = time.perf_counter()
        fields = {"meeting_id": mid}
        if hints:
            fields["asr_hotwords"] = "、".join(hints)
        result, elapsed = call("POST", "/api/process/upload", data=fields, files={"file": file})
        task = result["task_id"]
        item_report = {"meeting_id": mid, "task_id": task, "upload_seconds": elapsed, "phases": []}
        report["meetings"][name] = item_report
        save()
        while time.perf_counter() - started < 900:
            state, _ = call("GET", f"/api/process/tasks/{task}")
            phase = [state["stage"], state.get("index_status")]
            if not item_report["phases"] or item_report["phases"][-1]["phase"] != phase:
                item_report["phases"].append({"phase": phase, "seconds": round(time.perf_counter() - started, 3)})
            if state["status"] == "failed" or state.get("index_status") == "failed":
                raise RuntimeError(f"processing failed: {name}")
            if state["status"] == "succeeded" and state.get("index_status") == "ready":
                item_report["seconds"] = round(time.perf_counter() - started, 3)
                item_report["result"], _ = call("GET", f"/api/process/tasks/{task}/result")
                save()
                print("ready", name, item_report["seconds"], flush=True)
                return item_report
            time.sleep(.7)
        raise TimeoutError("processing timeout")

    def score_asr(item, row):
        references = prepared[item["id"]]["reference"]
        # CER requires the chronological interval annotation, generated only for scoring.
        grid = args.output / f"{item['id']}.TextGrid"
        grid.write_text("\n".join(f'intervals [{i}]:\n xmin = {r["start"]}\n xmax = {r["end"]}\n text = "{r["text"].replace(chr(34), "")}"'
                                   for i, r in enumerate(references, 1)), "utf-8")
        transcript = row["result"]["transcript"]
        row["cer"] = cer(grid, 0, prepared[item["id"]]["duration"], transcript, simplify=True)
        row["terms"] = {term: norm(term) in norm(transcript) for term in item["terms"]}
        reference = norm("".join(r["text"] for r in references))
        row["distractors"] = {term: norm(term) in norm(transcript) for term in item["hints"] if norm(term) not in reference}
        print("ASR", item["id"], row["cer"]["cer"], sum(row["terms"].values()), "/", len(row["terms"]), flush=True)
        save()

    try:
        login, report["login_seconds"] = call("POST", "/api/auth/login", json={"username": username, "password": password})
        session.headers["Authorization"] = "Bearer " + login["access_token"]
        if args.browser_only:
            environment = dict(os.environ, P2_TEST_URL=args.base, P2_TEST_USERNAME=username, P2_TEST_PASSWORD=password,
                P2_EXPANDED_REPORT=str(args.reuse.resolve()), P2_EXPANDED_PREPARED=str(args.prepared.resolve()))
            browser = subprocess.run(["node", str(ROOT / "tests/rag/p2_expanded_browser.cjs")], env=environment,
                                     capture_output=True, text=True, encoding="utf-8", timeout=240)
            if browser.returncode:
                raise RuntimeError("Chrome verification failed: " + browser.stderr[-1500:])
            report["browser"] = json.loads(browser.stdout.strip())
            print("Browser verified", report["browser"], flush=True)
            return
        if not args.asr_only:
            for item in manifest["controlled"]:
                if previous:
                    report["meetings"][item["id"]] = previous["meetings"][item["id"]]
                else:
                    upload(item, (item["id"] + ".txt", "\n".join(item["lines"]).encode("utf-8")))
        for item in manifest["public"]:
            if args.audio == "reuse":
                row = previous["meetings"][item["id"]]
                report["meetings"][item["id"]] = row
            else:
                with Path(prepared[item["id"]]["path"]).open("rb") as audio:
                    row = upload(item, (item["id"] + ".wav", audio), item["hints"] if args.audio == "hints" else None)
            score_asr(item, row)
        if not args.asr_only:
            for fixture in manifest["questions"]:
                if args.public_qa and not set(fixture["scope"]) & {item["id"] for item in manifest["public"]}:
                    continue
                ids = {report["meetings"][key]["meeting_id"]:key for key in fixture["scope"]}
                answer, seconds = call("POST", "/api/agent/ask", json={"meeting_ids": list(ids), "question": fixture["question"]})
                result = {"id": fixture["id"], "seconds": seconds, "answer": answer,
                          "facts": [any(norm(term) in norm(answer.get("answer", "")) for term in group) for group in fixture.get("groups", [])]}
                seen = set()
                sources = []
                for source in answer.get("sources", []):
                    mid = ids.get(source["meeting_id"])
                    assert mid, "out-of-scope citation"
                    seen.add(mid)
                    row = report["meetings"][mid]
                    audio_valid = None
                    text_valid = None
                    if source.get("audio_task_id"):
                        audio = session.get(args.base + f"/api/process/tasks/{source['audio_task_id']}/audio", headers={"Range": "bytes=0-63"}, timeout=20)
                        audio_valid = audio.status_code == 206 and source["audio_task_id"] == row["task_id"]
                        if audio_valid and source.get("start_time") is not None and source.get("end_time") is not None:
                            parts = [segment["text"].strip() for segment in row["result"]["segments"]
                                     if segment.get("start") is not None and segment.get("end") is not None
                                     and segment["start"] >= source["start_time"] - 1e-6 and segment["end"] <= source["end_time"] + 1e-6]
                            text_valid = source["content"].replace("\n", "").strip() == "".join(parts)
                    if source.get("line_start") is not None and source.get("task_id"):
                        segment_text = "\n".join(segment["text"] for segment in row["result"]["segments"]
                                                 if source["line_start"] <= segment.get("line_start", -1) <= source["line_end"])
                        text_valid = source["task_id"] == row["task_id"] and source["content"] in segment_text
                    sources.append({"id": mid, "audio_valid": audio_valid, "text_valid": text_valid})
                result["source_checks"] = sources
                result["required_sources"] = set(fixture.get("sources", [])) <= seen
                result["pass"] = (answer["status"] == "abstained" if fixture.get("refuse") else
                                  answer["status"] == "answered" and all(result["facts"]) and result["required_sources"])
                report["questions"].append(result)
                print("QA", fixture["id"], result["pass"], seconds, answer["status"], len(sources), flush=True)
                save()
        if args.tracking:
            imported = {}
            for name in ("launch1", "launch2", "launch3", "unresolved"):
                row = report["meetings"][name]
                items, _ = call("POST", f"/api/actions/import/{row['task_id']}")
                if not items["items"]:
                    existing, _ = call("GET", "/api/actions", params={"meeting_id": row["meeting_id"]})
                    items["items"] = existing["items"]
                imported[name] = items["items"]
            first = next(item for item in imported["launch1"] if "顾晓澜" in item["title"])
            second = next(item for item in imported["launch2"] if "顾晓澜" in item["title"])
            third = next(item for item in imported["launch3"] if "邵文彬" in item["title"])
            fourth = next(item for item in imported["unresolved"] if "邵文彬" in item["title"])
            def update(item, **values):
                return call("PATCH", f"/api/actions/{item['item_id']}", json=values)[0]
            update(second, related_item_id=first["item_id"], status="in_progress", progress_note="3月9日会议：报告正在编写")
            update(first, status="in_progress", due_date="2026-03-20", progress_note="继续编写报告")
            update(first, status="done", progress_note="3月16日会议确认测试报告已提交")
            update(second, status="done", progress_note="3月16日会议确认该项工作完成")
            update(fourth, related_item_id=third["item_id"], status="in_progress", progress_note="3月18日反馈整改正在进行")
            update(third, status="in_progress", due_date="2026-03-25", progress_note="尚待提交复验结果")
            completed, _ = call("GET", f"/api/actions/{first['item_id']}/progress")
            ongoing, _ = call("GET", f"/api/actions/{third['item_id']}/progress")
            assert completed["counts"]["done"] == 2 and ongoing["counts"]["in_progress"] == 2
            assert any(event.get("details") and event["details"].get("before") and
                       event["details"]["before"]["status"] == "in_progress" and event["status"] == "done" for event in completed["events"])
            detached = update(second, unlink=True)
            single, _ = call("GET", f"/api/actions/{second['item_id']}/progress")
            assert len(single["items"]) == 1 and detached["status"] == "done"
            update(second, related_item_id=first["item_id"])
            restored, _ = call("GET", f"/api/actions/{first['item_id']}/progress")
            assert restored["counts"]["done"] == 2
            report["tracking"] = {"completed": completed, "ongoing": ongoing, "detached": single, "restored": restored}
            save()
            print("Tracking verified", completed["counts"], ongoing["counts"], flush=True)
    finally:
        save()
        auth.disable(username)
        session.close()


if __name__ == "__main__":
    main()
