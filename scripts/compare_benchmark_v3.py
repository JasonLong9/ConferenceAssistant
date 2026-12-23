"""Print a concise Markdown comparison between two Benchmark V3 report.json files."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def fmt(val, suffix=""):
    if val is None:
        return "-"
    if isinstance(val, float):
        return f"{val}{suffix}"
    return f"{val}{suffix}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("optimized", type=Path)
    args = parser.parse_args()
    b = json.loads(args.baseline.read_text("utf-8"))
    o = json.loads(args.optimized.read_text("utf-8"))
    bq, oq = b.get("summary", {}).get("qa", {}), o.get("summary", {}).get("qa", {})
    bm, om = b.get("summary", {}).get("minutes", {}), o.get("summary", {}).get("minutes", {})

    print("## QA 对比（Benchmark V3，24 题）\n")
    print("| 指标 | 基线 | 优化后 |")
    print("| --- | ---: | ---: |")
    print(f"| 严格通过率 | {bq.get('passed')}/{bq.get('total')} ({round((bq.get('pass_rate') or 0)*100,1)}%) | {oq.get('passed')}/{oq.get('total')} ({round((oq.get('pass_rate') or 0)*100,1)}%) |")
    print(f"| 事实词组命中 | {bq.get('fact_hits')}/{bq.get('fact_total')} ({round((bq.get('fact_rate') or 0)*100,1)}%) | {oq.get('fact_hits')}/{oq.get('fact_total')} ({round((oq.get('fact_rate') or 0)*100,1)}%) |")
    print(f"| 子问题覆盖率 | {bq.get('subquestions_answered')}/{bq.get('subquestions_total')} ({round((bq.get('subquestion_coverage') or 0)*100,1)}%) | {oq.get('subquestions_answered')}/{oq.get('subquestions_total')} ({round((oq.get('subquestion_coverage') or 0)*100,1)}%) |")
    print(f"| 主张引文 ID 有效率 | {round((bq.get('claims_id_valid_rate') or 0)*100,1)}% | {round((oq.get('claims_id_valid_rate') or 0)*100,1)}% |")
    print(f"| 工作流语义支持率 | {round((bq.get('claims_wf_support_rate') or 0)*100,1)}% | {round((oq.get('claims_wf_support_rate') or 0)*100,1)}% |")
    print(f"| 二次引文核验支持率 | {bq.get('audit_claims_supported')}/{bq.get('audit_claims_total')} ({round((bq.get('audit_semantic_support_rate') or 0)*100,1)}%) | {oq.get('audit_claims_supported')}/{oq.get('audit_claims_total')} ({round((oq.get('audit_semantic_support_rate') or 0)*100,1)}%) |")
    print(f"| 原文 / 音频校验 | {bq.get('source_text_ok')} / {bq.get('source_audio_ok')} | {oq.get('source_text_ok')} / {oq.get('source_audio_ok')} |")
    print(f"| 平均 / P50 / P95 耗时 | {bq.get('mean_seconds')}s / {bq.get('p50_seconds')}s / {bq.get('p95_seconds')}s | {oq.get('mean_seconds')}s / {oq.get('p50_seconds')}s / {oq.get('p95_seconds')}s |")
    bu, ou = bq.get("usage") or {}, oq.get("usage") or {}
    print(f"| 模型请求数 | {fmt(bu.get('requests'))} | {fmt(ou.get('requests'))} |")
    print(f"| 输入 / 缓存 / 输出 Tokens | {fmt(bu.get('prompt_tokens'))} / {fmt(bu.get('cached_prompt_tokens'))} / {fmt(bu.get('completion_tokens'))} | {fmt(ou.get('prompt_tokens'))} / {fmt(ou.get('cached_prompt_tokens'))} / {fmt(ou.get('completion_tokens'))} |")
    print(f"| 估算费用 (CNY) | {fmt(bq.get('estimated_cost_cny'))} | {fmt(oq.get('estimated_cost_cny'))} |")

    print("\n## 决定与待办提取对比（真实中文会议录音）\n")
    print("| 指标 | 基线 | 优化后 |")
    print("| --- | ---: | ---: |")
    print(f"| 决定完整命中 | {bm.get('decisions_matched')}/{bm.get('decisions_total')} ({round((bm.get('decision_recall') or 0)*100,1)}%) | {om.get('decisions_matched')}/{om.get('decisions_total')} ({round((om.get('decision_recall') or 0)*100,1)}%) |")
    print(f"| 待办完整命中 | {bm.get('actions_matched')}/{bm.get('actions_total')} ({round((bm.get('action_recall') or 0)*100,1)}%) | {om.get('actions_matched')}/{om.get('actions_total')} ({round((om.get('action_recall') or 0)*100,1)}%) |")
    print(f"| 禁忌误判为决定 | {bm.get('forbidden_decision_hits')} | {om.get('forbidden_decision_hits')} |")
    print(f"| 负对照会议通过 | {bm.get('negative_control_pass')} | {om.get('negative_control_pass')} |")
    print(f"| 总耗时 | {bm.get('total_seconds')}s | {om.get('total_seconds')}s |")
    print(f"| 模型请求 / Tokens (in/out) | {bm.get('total_requests')} / {bm.get('total_prompt_tokens')}/{bm.get('total_completion_tokens')} | {om.get('total_requests')} / {om.get('total_prompt_tokens')}/{om.get('total_completion_tokens')} |")
    print(f"| 估算费用 (CNY) | {fmt(bm.get('estimated_cost_cny'))} | {fmt(om.get('estimated_cost_cny'))} |")


if __name__ == "__main__":
    main()
