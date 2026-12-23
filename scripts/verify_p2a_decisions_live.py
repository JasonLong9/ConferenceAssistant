"""Live end-to-end verification for P2-A temporal decision knowledge graph.

Uses the real 8090 API, MySQL, and Xing4.1-Preview against the frozen V3
harbor/south decision-evolution meetings, then cleans up temporary records.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    load_dotenv(ROOT / ".env", override=False)
    base = "http://127.0.0.1:8090"
    from meeting_rag.auth import AuthStore

    auth = AuthStore(os.environ["CONFERENCE_MYSQL_DSN"], os.environ["CONFERENCE_JWT_SECRET"], ttl=1800)
    suffix = secrets.token_hex(4)
    username, password = f"p2a-live-{suffix}", secrets.token_urlsafe(32)
    auth.set_user(username, password, ["operator"], [])
    session = requests.Session()
    created_projects: list[str] = []
    created_actions: list[str] = []
    out_dir = ROOT / ".tmp/p2a-live"
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {}

    def call(method: str, path: str, **kwargs):
        r = session.request(method, base + path, timeout=90, **kwargs)
        r.raise_for_status()
        return r.json() if r.content else None

    try:
        tok = call("POST", "/api/auth/login", json={"username": username, "password": password})["access_token"]
        session.headers["Authorization"] = f"Bearer {tok}"

        v3 = json.loads((ROOT / ".tmp/benchmark-v3/baseline/report.json").read_text("utf-8"))
        m = v3["meetings"]

        hp = call("POST", "/api/decisions/projects", json={"name": f"星港数据中心-验收-{suffix}", "description": "P2-A live verification"})
        sp = call("POST", "/api/decisions/projects", json={"name": f"南湾算力节点-验收-{suffix}", "description": "Independent project control"})
        created_projects.extend([hp["project_id"], sp["project_id"]])
        hpid, spid = hp["project_id"], sp["project_id"]

        # Bind meetings with real business dates (NOT upload timestamps!)
        for seq, (k, dt) in enumerate((
            ("v3_harbor1", "2026-04-02"),
            ("v3_harbor2", "2026-04-09"),
            ("v3_harbor3", "2026-04-16"),
            ("v3_harbor_coord", "2026-04-18"),
        ), 1):
            call("POST", f"/api/decisions/projects/{hpid}/meetings",
                 json={"meeting_id": m[k]["meeting_id"], "meeting_date": dt, "sequence_no": seq})
        call("POST", f"/api/decisions/projects/{spid}/meetings",
             json={"meeting_id": m["v3_south"]["meeting_id"], "meeting_date": "2026-04-16", "sequence_no": 1})

        # Seed structured decisions from the exact frozen V3 meetings with real task IDs
        d1 = call("POST", "/api/decisions", json={
            "project_id": hpid, "meeting_id": m["v3_harbor1"]["meeting_id"], "source_task_id": m["v3_harbor1"]["task_id"],
            "topic_key": "budget_schedule", "decided_at": "2026-04-02", "status": "active",
            "title": "星港一期正式决定：上线日期5月15日，设备采购预算上限120万元",
        })
        d2 = call("POST", "/api/decisions", json={
            "project_id": hpid, "meeting_id": m["v3_harbor2"]["meeting_id"], "source_task_id": m["v3_harbor2"]["task_id"],
            "topic_key": "budget_schedule", "decided_at": "2026-04-09", "status": "active",
            "title": "星港二期正式决定：因光纤施工延期，上线日期调整为5月22日，采购预算上限增加至135万元",
        })
        d3 = call("POST", "/api/decisions", json={
            "project_id": hpid, "meeting_id": m["v3_harbor3"]["meeting_id"], "source_task_id": m["v3_harbor3"]["task_id"],
            "topic_key": "budget_schedule", "decided_at": "2026-04-16", "status": "active",
            "title": "星港三期正式决定：上线日期维持5月22日不变，设备采购预算上限调减为128万元",
        })
        d4 = call("POST", "/api/decisions", json={
            "project_id": hpid, "meeting_id": m["v3_harbor_coord"]["meeting_id"], "source_task_id": m["v3_harbor_coord"]["task_id"],
            "topic_key": "budget_schedule", "decided_at": "2026-04-18", "status": "proposed",
            "title": "协调会运维组建议将预算提高到140万元，财务反对未形成共识，未修改4月16日决定",
        })
        ds = call("POST", "/api/decisions", json={
            "project_id": spid, "meeting_id": m["v3_south"]["meeting_id"], "source_task_id": m["v3_south"]["task_id"],
            "topic_key": "budget_schedule", "decided_at": "2026-04-16", "status": "active",
            "title": "南湾独立项目正式决定：上线日期5月15日，设备采购预算上限90万元",
        })

        # Run REAL Xing4.1-Preview evolution analysis inside harbor project only!
        analysis = call("POST", f"/api/decisions/projects/{hpid}/analyze", json={"apply": True})
        active_h = call("GET", f"/api/decisions/active?project_id={hpid}")["decisions"]
        active_s = call("GET", f"/api/decisions/active?project_id={spid}")["decisions"]
        timeline = call("GET", f"/api/decisions/{d3['decision_id']}/timeline")

        # Verify cross-project relation is blocked by the real API (422)
        cross_err = session.post(base + "/api/decisions/relations", json={
            "from_id": d3["decision_id"], "relation_type": "supersedes", "to_id": ds["decision_id"],
        }, timeout=15)
        assert cross_err.status_code == 422, f"expected 422 for cross-project link, got {cross_err.status_code}"

        # Verify stalled-action alert across 3 chronological meetings
        a1 = call("POST", "/api/actions", json={"meeting_id": m["v3_harbor1"]["meeting_id"], "title": "UPS电池整改验收", "owner": "林若冰", "status": "pending"})
        a2 = call("POST", "/api/actions", json={"meeting_id": m["v3_harbor2"]["meeting_id"], "title": "UPS电池整改验收", "owner": "林若冰", "status": "in_progress", "related_item_id": a1["item_id"]})
        a3 = call("POST", "/api/actions", json={"meeting_id": m["v3_harbor3"]["meeting_id"], "title": "UPS电池整改验收", "owner": "林若冰", "status": "in_progress", "related_item_id": a2["item_id"]})
        created_actions.extend([a1["item_id"], a2["item_id"], a3["item_id"]])
        stalled = call("GET", f"/api/decisions/stalled-actions?project_id={hpid}&min_meetings=3")["items"]

        # Verify real POST /api/decisions/import/{task_id} on an actual audio meeting preserves source_segments!
        imp_proj = call("POST", "/api/decisions/projects", json={"name": f"真实导入验收-{suffix}", "description": "import_from_minutes check"})
        created_projects.append(imp_proj["project_id"])
        closing = m["aishell_closing"]
        imp_res = call("POST", f"/api/decisions/import/{closing['task_id']}", json={
            "project_id": imp_proj["project_id"], "meeting_date": "2026-03-01", "sequence_no": 1,
        })
        assert len(imp_res["added"]) >= 1 and all(len(d["source_segments"]) >= 1 for d in imp_res["added"]), f"import failed: {imp_res}"

        # Verify POST /api/agent/ask hits decision_graph directly for temporal queries!
        qa_active = call("POST", "/api/agent/ask", json={
            "meeting_ids": [m["v3_harbor1"]["meeting_id"], m["v3_harbor2"]["meeting_id"], m["v3_harbor3"]["meeting_id"]],
            "question": "当前仍然有效的决定有哪些？",
        })
        assert qa_active["status"] == "answered" and qa_active["evidence_reason"] == "decision_graph", qa_active
        assert "128万元" in qa_active["answer"]

        report = {
            "analysis_proposals": len(analysis["proposals"]),
            "analysis_applied": len(analysis["applied"]),
            "applied_relations": analysis["applied"],
            "harbor_active_count": len(active_h),
            "harbor_active_titles": [d["title"] for d in active_h],
            "south_active_count": len(active_s),
            "cross_project_rejected_status": cross_err.status_code,
            "timeline_nodes": len(timeline["decisions"]),
            "timeline_relations": len(timeline["relations"]),
            "stalled_actions_count": len(stalled),
            "stalled_action_meetings": stalled[0]["meeting_count"] if stalled else 0,
            "real_audio_import_count": len(imp_res["added"]),
            "real_audio_import_has_segments": all(len(d["source_segments"]) >= 1 for d in imp_res["added"]),
            "qa_structured_evidence_reason": qa_active["evidence_reason"],
            "qa_structured_citations": len(qa_active["citations"]),
        }
        (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        assert len(active_h) == 1 and "128万元" in active_h[0]["title"], f"unexpected active harbor decision: {active_h}"
        assert len(active_s) == 1 and "90万元" in active_s[0]["title"]
        assert len(stalled) == 1 and stalled[0]["meeting_count"] == 3
        print("P2A_LIVE_OK")
    finally:
        for aid in created_actions:
            try:
                session.delete(base + f"/api/actions/{aid}", timeout=10)
            except Exception:
                pass
        for pid in created_projects:
            try:
                session.delete(base + f"/api/decisions/projects/{pid}", timeout=10)
            except Exception:
                pass
        auth.disable(username)
        session.close()


if __name__ == "__main__":
    main()
