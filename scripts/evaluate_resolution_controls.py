"""Compare current-decision false positives on frozen public negative controls."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import types
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reuse-setup", type=Path, required=True)
    parser.add_argument("--baseline", default="5592087")
    parser.add_argument("--base", default="http://127.0.0.1:8090")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    from meeting_rag import minutes
    from meeting_rag.auth import AuthStore
    from meeting_rag.real_agent import ChatClient

    manifest = json.loads((ROOT / "eval_data/p0_resolution_negative_controls.json").read_text("utf-8"))
    meeting_map = json.loads(args.reuse_setup.read_text("utf-8"))["meetings"]
    # Load a historical generator in memory, without switching the shared
    # worktree or changing the production server.
    revision = subprocess.check_output(["git", "rev-parse", "--verify", args.baseline + "^{commit}"], cwd=ROOT, text=True).strip()
    code = subprocess.check_output(["git", "show", revision + ":meeting_rag/minutes.py"], cwd=ROOT)
    baseline = types.ModuleType("meeting_rag._historical_minutes")
    baseline.__package__ = "meeting_rag"
    exec(compile(code, "historical_minutes.py", "exec"), baseline.__dict__)

    auth = AuthStore(os.environ["CONFERENCE_MYSQL_DSN"], os.environ["CONFERENCE_JWT_SECRET"], ttl=1800)
    username, password = "resolution-control-" + secrets.token_hex(5), secrets.token_urlsafe(32)
    auth.set_user(username, password, ["operator"], [])
    session = requests.Session()
    session.trust_env = False
    report = {"baseline_revision": revision, "fixtures": [], "summary": {}}
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")

    try:
        login = session.post(args.base + "/api/auth/login", json={"username": username, "password": password}, timeout=30)
        login.raise_for_status()
        session.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        for index, fixture in enumerate(manifest["fixtures"]):
            key = fixture["key"]
            response = session.get(args.base + f"/api/process/tasks/{meeting_map[key]['task_id']}/result", timeout=30)
            response.raise_for_status()
            segments = response.json()["segments"]
            row = {"key": key}
            # Rotate execution order to reduce systematic provider cache bias.
            generators = [("baseline", baseline.generate), ("current", minutes.generate)]
            if index % 2:
                generators.reverse()
            for label, generate in generators:
                client, coverage = ChatClient(), {}
                started = time.perf_counter()
                notes = generate(client, segments, coverage=coverage)
                count_d, count_a = len(notes.get("决定", [])), len(notes.get("待办", []))
                row[label] = {"decision_count": count_d, "action_count": count_a,
                              "pass": count_d == fixture["decision_count"] and count_a == fixture["action_count"],
                              "seconds": round(time.perf_counter() - started, 3),
                              "coverage": coverage, "usage": client.usage_snapshot(),
                              "minutes": notes}
            report["fixtures"].append(row)
            print(key, [(label, row[label]["decision_count"], row[label]["action_count"], row[label]["seconds"])
                        for label in ("baseline", "current")], flush=True)
            save()
        for label in ("baseline", "current"):
            rows = [r[label] for r in report["fixtures"]]
            report["summary"][label] = {
                "passed": sum(r["pass"] for r in rows), "total": len(rows),
                "false_decisions": sum(r["decision_count"] for r in rows),
                "false_actions": sum(r["action_count"] for r in rows),
                "seconds": round(sum(r["seconds"] for r in rows), 3),
                "model_requests": sum(r["usage"]["requests"] for r in rows),
            }
        save()
        print(report["summary"])
    finally:
        auth.disable(username)
        session.close()


if __name__ == "__main__":
    main()
