"""Run the frozen P0 fixtures against a real isolated HTTP API and worker."""
import argparse
import importlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

import requests
import uvicorn
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def cer(reference_path, start, end, hypothesis, *, simplify=False):
    """Chronological, normalized character edit distance against TextGrid."""
    raw = reference_path.read_text(encoding="utf-8")
    rows = [(float(a), t) for a, b, t in re.findall(
        r'intervals \[\d+\]:\s*xmin = ([\d.]+)\s*xmax = ([\d.]+)\s*text = "([^"]*)"', raw)
        if start - 1e-6 <= float(a) and float(b) <= end + 1e-6 and t.strip()]
    def normalize(text):
        text = re.sub(r"<[^>]*>", "", unicodedata.normalize("NFKC", text).casefold())
        if simplify:
            from opencc import OpenCC
            text = OpenCC("t2s").convert(text)
        return "".join(c for c in text if c.isalnum())
    ref = normalize("".join(t for _, t in sorted(rows)))
    hyp = normalize(hypothesis)
    if not ref:
        raise ValueError("reference contains no transcription in selected interval")
    # Exact bit-parallel Levenshtein distance.
    mask, top = (1 << len(ref)) - 1, 1 << (len(ref) - 1)
    equality = {}
    for i, char in enumerate(ref):
        equality[char] = equality.get(char, 0) | (1 << i)
    pv, mv, score = mask, 0, len(ref)
    for char in hyp:
        eq = equality.get(char, 0)
        xv = eq | mv
        xh = (((eq & pv) + pv) ^ pv) | eq
        ph, mh = mv | ~(xh | pv), pv & xh
        score += (1 if ph & top else 0) - (1 if mh & top else 0)
        ph, mh = (ph << 1) | 1, mh << 1
        pv, mv = (mh | ~(xv | ph)) & mask, (ph & xv) & mask
    return {"reference_characters": len(ref), "hypothesis_characters": len(hyp),
            "edit_distance": score, "cer": round(score / len(ref), 5)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--port", type=int, default=18090)
    parser.add_argument("--audio", type=Path, help="optional public recording for pipeline regression")
    parser.add_argument("--browser", action="store_true", help="run Chrome regression via installed playwright-core")
    parser.add_argument("--browser-existing", action="store_true", help="recheck the browser using a completed isolated report")
    parser.add_argument("--holdout", type=Path, help="public audio manifest; run only the annotated third-party recording")
    parser.add_argument("--reference", type=Path, help="local public TextGrid for holdout CER")
    parser.add_argument("--baseline-ref", help="load the prior tracked API/minutes/agent modules into this isolated process")
    parser.add_argument("--asr-baseline-ref", help="load prior tracked ASR and processing modules for a matched audio run")
    args = parser.parse_args()
    if args.browser_existing:
        if not (args.output / "report.json").is_file():
            parser.error("--browser-existing requires a completed report directory")
        args.browser = True
    else:
        args.output.mkdir(parents=True, exist_ok=False)
    load_dotenv(ROOT / ".env")
    if args.asr_baseline_ref:
        if not re.fullmatch(r"[0-9a-f]{7,40}", args.asr_baseline_ref):
            parser.error("asr-baseline-ref must be an explicit commit hash")
        for name in ("audio_speakers", "asr_review", "processing"):
            module = importlib.import_module("meeting_rag." + name)
            source = subprocess.check_output(["git", "show", f"{args.asr_baseline_ref}:meeting_rag/{name}.py"], cwd=ROOT)
            exec(compile(source, f"{args.asr_baseline_ref}:{name}.py", "exec"), module.__dict__)
    if args.baseline_ref:
        if not re.fullmatch(r"[0-9a-f]{7,40}", args.baseline_ref):
            parser.error("baseline-ref must be an explicit commit hash")
        for name in ("minutes", "real_agent", "agent_api"):
            module = importlib.import_module("meeting_rag." + name)
            source = subprocess.check_output(["git", "show", f"{args.baseline_ref}:meeting_rag/{name}.py"], cwd=ROOT)
            exec(compile(source, f"{args.baseline_ref}:{name}.py", "exec"), module.__dict__)
    from meeting_rag.agent_api import create_agent_app
    from meeting_rag.processing import MaterialProcessor, TaskStore, run_worker
    from meeting_rag.real_agent import ChatClient
    from meeting_rag.service import RagService
    from meeting_rag.vectors import ChromaIndex, OnnxBGEEmbedding

    client = ChatClient()
    service = RagService(args.output / "chunks.sqlite3",
                         ChromaIndex(args.output / "chroma", OnnxBGEEmbedding(local_files_only=True)),
                         retrieval="hybrid")
    store = TaskStore(args.output / "jobs.sqlite3", args.output / "storage")
    processor = MaterialProcessor(store, minutes_client=client)
    token = secrets.token_urlsafe(32)
    api = create_agent_app(service, client, processing_store=store, access_tokens={token: None},
                           frontend_dir=ROOT / "frontend/dist" if args.browser else None)
    server = uvicorn.Server(uvicorn.Config(api, host="127.0.0.1", port=args.port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{args.port}"
    session = requests.Session()
    session.headers["Authorization"] = "Bearer " + token
    deadline = time.monotonic() + 40
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("HTTP server did not start")
        time.sleep(.1)
    report = {"model": client.model, "plan": args.baseline_ref or args.asr_baseline_ref or "working-tree",
              "profile": "SQLite/Chroma/BGE hybrid, real Xing, isolated bearer", "meetings": []}
    def persist():
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def call(method, route, **kwargs):
        start = time.perf_counter()
        response = session.request(method, base + route, timeout=240, **kwargs)
        response.raise_for_status()
        return response.json(), round(time.perf_counter() - start, 3)

    def upload(meeting, filename, data):
        started = time.perf_counter()
        before = client.usage_snapshot() if hasattr(client, "usage_snapshot") else None
        result, elapsed = call("POST", "/api/process/upload", data={"meeting_id": meeting},
                               files={"file": (filename, data)})
        task = result["task_id"]
        worker = threading.Thread(target=run_worker, args=(store, processor), kwargs={"once": True}, daemon=True)
        worker.start()
        phases = []
        while time.perf_counter() - started < 900:
            state, _ = call("GET", "/api/process/tasks/" + task)
            phase = [state["stage"], state.get("index_status")]
            if not phases or phases[-1]["phase"] != phase:
                phases.append({"phase": phase, "elapsed": round(time.perf_counter() - started, 3)})
            if state["status"] == "failed" or state.get("index_status") == "failed":
                raise RuntimeError("processing/indexing failed")
            if state["status"] == "succeeded" and state.get("index_status") == "ready":
                payload, _ = call("GET", f"/api/process/tasks/{task}/result")
                result = {"task": task, "upload": elapsed, "total": round(time.perf_counter() - started, 3),
                          "phases": phases, "result": payload}
                if before is not None:
                    after = client.usage_snapshot()
                    result["usage"] = {key: after[key] - before[key] for key in before}
                return result
            time.sleep(.5)
        raise TimeoutError("processing timeout")

    def verify_browser(existing_report):
        old, new = existing_report["meetings"][0], existing_report["revision"]
        environment = dict(os.environ, P0_TEST_TOKEN=token, P0_TEST_URL=base,
                           P0_TEST_OLD_TASK=old["task"], P0_TEST_NEW_TASK=new["task"],
                           P0_TEST_OUTPUT=str(args.output.resolve()))
        if "audio" in existing_report:
            environment["P0_TEST_AUDIO_TASK"] = existing_report["audio"]["task"]
        web = subprocess.run(["node", str(ROOT / "tests/rag/p0_browser.cjs")],
                             env=environment, capture_output=True, text=True, timeout=150)
        if web.returncode:
            raise RuntimeError("browser regression failed: " + web.stderr[-2000:])
        return {"exit_code": web.returncode, "result": web.stdout.strip()}

    try:
        if args.browser_existing:
            existing = json.loads((args.output / "report.json").read_text(encoding="utf-8"))
            result = verify_browser(existing)
            (args.output / "browser-recheck.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            print(result["result"], flush=True)
            return
        report["unauthorized_status"] = requests.get(base + "/api/agent/mode", timeout=5).status_code
        report["authorized_mode"], report["auth_seconds"] = call("GET", "/api/agent/mode")
        if args.holdout:
            if not args.audio or not args.reference:
                parser.error("--holdout requires --audio and --reference")
            fixture = json.loads(args.holdout.read_text(encoding="utf-8"))
            row = upload("p0-independent-public", args.audio.name, args.audio.read_bytes())
            report["holdout"] = row
            row["cer"] = cer(args.reference, fixture["start_seconds"], fixture["end_seconds"],
                             row["result"]["transcript"])
            row["qa"] = []
            persist()
            for question in fixture["questions"]:
                answer, elapsed = call("POST", "/api/agent/ask", json={"meeting_id": "p0-independent-public",
                                                                         "question": question["question"]})
                row["qa"].append(dict(answer, seconds=elapsed, question=question["question"]))
                persist()
            print("holdout", row["total"], row["cer"], [q["seconds"] for q in row["qa"]], flush=True)
            return
        fixtures = json.loads((ROOT / "eval_data/p0_independent_meetings.json").read_text(encoding="utf-8"))
        for fixture in fixtures["meetings"]:
            mid = "p0-" + fixture["id"]
            row = upload(mid, "meeting.txt", "\n".join(fixture["lines"]).encode("utf-8"))
            row["id"] = fixture["id"]
            row["qa"] = []
            report["meetings"].append(row)
            persist()
            for question in fixture["questions"]:
                answer, seconds = call("POST", "/api/agent/ask", json={"meeting_id": mid, "question": question["question"]})
                answer["seconds"] = seconds
                answer["question"] = question["question"]
                row["qa"].append(answer)
                persist()
            print(mid, row["total"], [q["seconds"] for q in row["qa"]], flush=True)
        if args.audio:
            report["audio"] = upload("p0-public-audio", args.audio.name, args.audio.read_bytes())
            audio_task = report["audio"]["task"]
            answer, elapsed = call("POST", "/api/agent/ask", json={
                "meeting_id": "p0-public-audio", "task_id": audio_task,
                "question": "原文提到4月11日表决的结果是什么？"})
            report["audio"]["qa"] = dict(answer, seconds=elapsed)
            response = session.get(base + f"/api/process/tasks/{audio_task}/audio",
                                   headers={"Range": "bytes=0-63"}, timeout=20)
            report["audio"]["range_status"] = response.status_code
            report["audio"]["range_bytes"] = len(response.content)
            persist()
        # Two conflicting revisions and an ungrounded manual edit exercise real routes.
        old = report["meetings"][0]
        mid = "p0-library"
        replacement = "馆长：正式决定试开放时只开放三楼，一楼和二楼关闭。"
        new = upload(mid, "revision.txt", replacement.encode("utf-8"))
        report["revision"] = new
        for name, task in (("old", old["task"]), ("new", new["task"])):
            answer, elapsed = call("POST", "/api/agent/ask", json={"meeting_id": mid, "task_id": task,
                                                                       "question": "会议作出了哪些决定？"})
            report["revision"][name + "_qa"] = dict(answer, seconds=elapsed)
        notes = {"决定": [{"text": "确定全面开放四楼。", "segments": [0]}]}
        report["revision"]["edited"], _ = call("PUT", f"/api/process/tasks/{new['task']}/minutes", json={"minutes": notes})
        answer, elapsed = call("POST", "/api/agent/ask", json={"meeting_id": mid, "task_id": new["task"],
                                                                  "question": "会议作出了哪些决定？"})
        report["revision"]["edited_qa"] = dict(answer, seconds=elapsed)
        answer, elapsed = call("POST", "/api/agent/ask", json={"meeting_id": mid, "task_id": old["task"],
                                                                  "question": "预约说明包括哪两项内容？"})
        report["revision"]["old_detail_qa"] = dict(answer, seconds=elapsed)
        report["revision"]["wrong_meeting_status"] = session.post(base + "/api/agent/ask", json={
            "meeting_id": "p0-clinic", "task_id": old["task"], "question": "会议做了什么决定？"}, timeout=10).status_code
        history, _ = call("GET", "/api/agent/history", params={"meeting_id": mid, "task_id": old["task"]})
        report["revision"]["history_version_ids"] = [turn.get("task_id") for turn in history["turns"]]
        persist()
        if args.browser:
            report["browser"] = verify_browser(report)
            persist()
    finally:
        server.should_exit = True
        thread.join(10)
        service.close()


if __name__ == "__main__":
    main()
