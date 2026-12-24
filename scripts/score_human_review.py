"""Export blinded review sheets and score double-blind human annotations.

Keeps human semantic evaluation strictly separated from lexical reference-checklist
matching. Distinct reviewer IDs are required. Reviewer independence must be
established by the review organizer.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import random
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LABELS = (
    "valid_decision",
    "valid_action",
    "wrong_category",
    "duplicate",
    "tentative_or_false",
    "unsupported",
)


def _blind_id(meeting_key: str, category: str, text: str, segments: list[int]) -> str:
    payload = json.dumps([meeting_key, category, text, segments], ensure_ascii=False)
    return "hr-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def export_blind_sheet(report_path: Path, output_path: Path, *, seed: int = 42,
                       sources: dict[str, list[dict]] | None = None) -> dict[str, Any]:
    """Export shuffled, source-grounded items without exposing model or run metadata."""
    report = json.loads(report_path.read_text(encoding="utf-8"))
    items: list[dict[str, Any]] = []
    occurrences: dict[str, int] = {}
    for meeting_key, entry in sorted((report.get("minutes") or {}).items()):
        minutes = entry.get("minutes") or {}
        for category in ("决定", "待办"):
            for row in minutes.get(category) or []:
                text = (row.get("text") or "").strip()
                indices = row.get("segments") or []
                if any(type(i) is not int or i < 0 for i in indices):
                    raise ValueError(f"Invalid segment reference in {meeting_key}")
                segs = sorted(set(indices))
                if not text:
                    raise ValueError(f"Empty candidate in {meeting_key}")
                key = _blind_id(meeting_key, category, text, segs)
                occurrences[key] = occurrences.get(key, 0) + 1
                count = occurrences[key]
                items.append({
                    "item_id": key if count == 1 else f"{key}-{count}",
                    "meeting_key": meeting_key,
                    "predicted_category": category,
                    "text": text,
                    "segments": segs,
                    "human_label": None,
                    "notes": "",
                })
                if sources is not None:
                    segments = sources.get(meeting_key, [])
                    if not segs or segs[-1] >= len(segments) or any(not segments[i].get("text") for i in segs):
                        raise ValueError(f"Missing source for {meeting_key}: {segs}")
                    items[-1]["evidence"] = [
                        {"index": i, **{k: segments[i][k] for k in ("text", "start", "end", "start_time", "end_time")
                                        if k in segments[i]}} for i in segs
                    ]
    if not items:
        raise ValueError("No review candidates in this report.")
    rng = random.Random(seed)
    rng.shuffle(items)
    sheet = {
        "schema_version": "1.0",
        "blinded": True,
        "reviewer_id": "",
        "allowed_labels": list(LABELS),
        "instructions": (
            "请独立核对对应原文/录音片段，为每条候选选择唯一标签："
            "valid_decision（原文确有当场决定/规则）、"
            "valid_action（原文确有明确交办/承诺）、"
            "wrong_category（有依据但分错决定/待办）、"
            "duplicate（与本场另一条语义重复）、"
            "tentative_or_false（未决建议/既有进展/误提）、"
            "unsupported（原文无依据或曲解否定/数字/对象）。"
        ),
        "items": items,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(sheet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sheet


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Compute unweighted Cohen's kappa over paired categorical annotations."""
    n = len(pairs)
    if n == 0:
        return None
    agree = sum(1 for a, b in pairs if a == b)
    p_o = agree / n
    counts_a: dict[str, int] = {}
    counts_b: dict[str, int] = {}
    for a, b in pairs:
        counts_a[a] = counts_a.get(a, 0) + 1
        counts_b[b] = counts_b.get(b, 0) + 1
    p_e = sum((counts_a[k] / n) * (counts_b.get(k, 0) / n) for k in counts_a)
    if abs(1.0 - p_e) < 1e-12:
        return None
    return round((p_o - p_e) / (1.0 - p_e), 4)


def _index_items(sheet):
    items = sheet.get("items") or []
    if not items:
        raise ValueError("Empty review sheet.")
    indexed = {}
    for row in items:
        key = row.get("item_id")
        if not isinstance(key, str) or not key.strip() or key in indexed:
            raise ValueError("Missing or duplicate item_id.")
        if row.get("predicted_category") not in ("决定", "待办"):
            raise ValueError(f"Invalid category for {key}")
        indexed[key] = row
    return indexed


def score_double_blind(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """Compare two independent human review sheets and summarize semantic quality."""
    r1 = str(first.get("reviewer_id") or "").strip()
    r2 = str(second.get("reviewer_id") or "").strip()
    if not r1 or not r2:
        raise ValueError("Both review sheets must specify a non-empty reviewer_id.")
    if r1.casefold() == r2.casefold():
        raise ValueError("Independent double-blind review requires two distinct reviewer_id values.")

    map1 = _index_items(first)
    map2 = _index_items(second)
    if set(map1) != set(map2):
        raise ValueError("Review sheets must contain the exact same set of item_id entries.")

    pairs: list[tuple[str, str]] = []
    disagreements: list[dict[str, Any]] = []
    agreed_counts: dict[str, int] = {label: 0 for label in LABELS}
    by_category: dict[str, dict[str, int]] = {"决定": {"total": 0, "valid": 0}, "待办": {"total": 0, "valid": 0}}
    for item_id in sorted(map1):
        for field in ("meeting_key", "predicted_category", "text", "segments", "evidence", "evidence_window"):
            if map1[item_id].get(field) != map2[item_id].get(field):
                raise ValueError(f"Mismatched {field} for {item_id}")
        a = map1[item_id].get("human_label")
        b = map2[item_id].get("human_label")
        if a not in LABELS or b not in LABELS:
            raise ValueError(f"Invalid or missing human_label for {item_id}: ({a!r}, {b!r})")
        pairs.append((a, b))
        cat = map1[item_id].get("predicted_category")
        if a == b:
            agreed_counts[a] += 1
            if cat in by_category:
                by_category[cat]["total"] += 1
                expected = "valid_decision" if cat == "决定" else "valid_action"
                if a == expected:
                    by_category[cat]["valid"] += 1
        else:
            disagreements.append({
                "item_id": item_id,
                "meeting_key": map1[item_id].get("meeting_key"),
                "predicted_category": cat,
                "text": map1[item_id].get("text"),
                "reviewer_1": {"id": r1, "label": a, "notes": map1[item_id].get("notes", "")},
                "reviewer_2": {"id": r2, "label": b, "notes": map2[item_id].get("notes", "")},
            })

    total = len(pairs)
    agreed = total - len(disagreements)
    return {
        "reviewer_count": 2,
        "reviewers": [r1, r2],
        "items_total": total,
        "agreed_items": agreed,
        "agreement_rate": round(agreed / total, 4) if total else None,
        "cohen_kappa": cohen_kappa(pairs),
        "disagreements": disagreements,
        "agreed_label_counts": agreed_counts,
        "agreed_semantic_precision": {
            cat: (round(stats["valid"] / stats["total"], 4) if stats["total"] else None)
            for cat, stats in by_category.items()
        },
        "note": "分歧项须经裁决后再合并为最终人工语义精确率；本结果不得与词表参考 F1 混用。",
    }


_LABEL_ZH = {
    "valid_decision": ("有效决定", "原文确有当场决定或规则"),
    "valid_action": ("有效待办", "原文确有明确交办或承诺"),
    "wrong_category": ("分类有误", "有依据但分错决定/待办"),
    "duplicate": ("重复条目", "与本场另一条语义重复"),
    "tentative_or_false": ("未决或误提", "未决建议、既有进展或误提"),
    "unsupported": ("缺乏依据", "原文无依据或曲解否定/数字/对象"),
}


def render_review_html(sheet: dict[str, Any], output_path: Path, *, title: str = "ConferenceAssistant 双人盲评标注台") -> Path:
    """Render an offline, zero-dependency HTML annotation page for one blinded worksheet.

    Auto-saves progress in localStorage keyed by sheet fingerprint and exports
    a completed JSON sheet directly consumable by ``score_human_review.py score``.
    """
    _index_items(sheet)
    fingerprint = hashlib.sha256(
        json.dumps([row["item_id"] for row in sheet["items"]], ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    # Escape '<' so embedded JSON can never close the <script> element.
    sheet_json = json.dumps(sheet, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    labels_json = json.dumps(
        [{"id": key, "name": _LABEL_ZH[key][0], "desc": _LABEL_ZH[key][1], "hotkey": str(idx)}
         for idx, key in enumerate(LABELS, 1)],
        ensure_ascii=False,
    ).replace("<", "\\u003c")
    safe_title = html.escape(title)
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{safe_title}</title>
<style>
  :root {{ --bg:#f4f6f9; --card:#fff; --ink:#17202a; --muted:#566573; --line:#d5dce4; --accent:#1b5e91; --ok:#1e8449; --warn:#b7791f; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--ink); }}
  header {{ background:var(--card); border-bottom:1px solid var(--line); padding:12px 20px; display:flex; flex-wrap:wrap; gap:12px; align-items:center; justify-content:space-between; position:sticky; top:0; z-index:2; }}
  header h1 {{ font-size:16px; margin:0; }}
  .controls {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; }}
  input[type=text], textarea {{ border:1px solid var(--line); border-radius:6px; padding:6px 10px; font:inherit; color:var(--ink); background:#fff; }}
  button {{ border:1px solid var(--line); background:#fff; color:var(--ink); border-radius:6px; padding:6px 12px; font:inherit; cursor:pointer; }}
  button:hover {{ border-color:var(--accent); }}
  button.primary {{ background:var(--accent); color:#fff; border-color:var(--accent); }}
  button.active {{ background:#e8f1f8; border-color:var(--accent); color:var(--accent); font-weight:600; }}
  main {{ max-width:960px; margin:18px auto; padding:0 16px 40px; }}
  .progress {{ height:6px; background:#dce3eb; border-radius:4px; overflow:hidden; margin-bottom:12px; }}
  .progress > div {{ height:100%; background:var(--ok); transition:width .2s; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:18px; margin-bottom:14px; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; color:var(--muted); font-size:12px; margin-bottom:10px; }}
  .tag {{ background:#eef2f7; border:1px solid var(--line); border-radius:4px; padding:2px 8px; color:var(--ink); }}
  .tag.dec {{ background:#eafaf1; border-color:#a9dfbf; color:#196f3d; }}
  .tag.act {{ background:#ebf5fb; border-color:#aed6f1; color:#1b4f72; }}
  .cand {{ font-size:16px; font-weight:600; padding:12px 14px; background:#f8fafc; border-left:4px solid var(--accent); border-radius:4px; margin-bottom:14px; }}
  .labels {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:8px; margin-bottom:12px; }}
  .label-btn {{ text-align:left; padding:10px 12px; border-radius:8px; display:flex; flex-direction:column; gap:2px; }}
  .label-btn strong {{ font-size:14px; }}
  .label-btn span {{ font-size:12px; color:var(--muted); }}
  .ev-list {{ display:flex; flex-direction:column; gap:8px; max-height:360px; overflow:auto; padding-right:4px; }}
  .ev-row {{ border:1px solid var(--line); border-radius:6px; padding:8px 10px; background:#fbfcfd; }}
  .ev-head {{ font-size:12px; color:var(--muted); margin-bottom:2px; font-family:ui-monospace,Consolas,monospace; }}
  .nav {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:12px; }}
  .hint {{ color:var(--muted); font-size:12px; margin-top:8px; }}
  .warn {{ color:var(--warn); font-size:12px; }}
</style>
</head>
<body>
<header>
  <div>
    <h1 id="title"></h1>
    <div class="hint" id="stats"></div>
    <div class="warn" role="alert" id="saveWarning"></div>
  </div>
  <div class="controls">
    <label>复核者 ID：<input id="reviewer" type="text" placeholder="例如 reviewer-1" size="14" /></label>
    <button id="exportBtn" class="primary">导出完成表 JSON</button>
    <button id="resetBtn">清空本地进度</button>
  </div>
</header>
<main>
  <div class="progress"><div id="bar"></div></div>
  <div class="controls" style="margin-bottom:12px;">
    <button data-filter="all" class="active">全部</button>
    <button data-filter="todo">未标注</button>
    <button data-filter="决定">决定</button>
    <button data-filter="待办">待办</button>
    <span class="hint">快捷键：1-6 选标签 · ←/→ 切换 · U 跳到下一条未标注</span>
  </div>
  <div id="inst" class="card hint" style="padding:10px 14px;"></div>
  <div id="panel" class="card"></div>
</main>
<script>
const SHEET = {sheet_json};
const LABELS = {labels_json};
const STORAGE_KEY = "ca.human_review.{fingerprint}." + (new URLSearchParams(location.search).get("slot") || "default");
let state = {{ reviewer_id: SHEET.reviewer_id || "", items: {{}} }};
try {{
  const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
  if (saved && saved.items && typeof saved.items === "object" && typeof saved.reviewer_id === "string") state = saved;
}} catch (_) {{
  document.getElementById("saveWarning").textContent = "无法读取本地进度，请检查浏览器存储设置。";
}}
let filter = "all";
let pos = 0;

function persist() {{
  const warning = document.getElementById("saveWarning");
  try {{
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    warning.textContent = "";
  }} catch (_) {{
    warning.textContent = "自动保存失败。请保持页面打开，完成标注后导出文件。";
  }}
}}
function fmtTime(v) {{
  if (typeof v !== "number" || !isFinite(v)) return "";
  const total = Math.max(0, Math.floor(v));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = n => String(n).padStart(2, "0");
  return h ? `${{h}}:${{pad(m)}}:${{pad(s)}}` : `${{pad(m)}}:${{pad(s)}}`;
}}
function getLabel(row) {{
  return (state.items[row.item_id] && state.items[row.item_id].human_label) || row.human_label || null;
}}
function getNotes(row) {{
  if (state.items[row.item_id] && typeof state.items[row.item_id].notes === "string") return state.items[row.item_id].notes;
  return row.notes || "";
}}
function setEntry(row, patch) {{
  const prev = state.items[row.item_id] || {{ human_label: row.human_label || null, notes: row.notes || "" }};
  state.items[row.item_id] = Object.assign({{}}, prev, patch);
  persist();
}}
function visibleItems() {{
  return SHEET.items.filter(row => {{
    if (filter === "todo") return !getLabel(row);
    if (filter === "决定" || filter === "待办") return row.predicted_category === filter;
    return true;
  }});
}}
function el(tag, props, text) {{
  const node = document.createElement(tag);
  if (props) Object.assign(node, props);
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}}
function render() {{
  document.getElementById("title").textContent = document.title;
  document.getElementById("inst").textContent = SHEET.instructions || "";
  const revInput = document.getElementById("reviewer");
  if (document.activeElement !== revInput) revInput.value = state.reviewer_id || "";
  const total = SHEET.items.length;
  const done = SHEET.items.filter(r => !!getLabel(r)).length;
  document.getElementById("stats").textContent = `已标注 ${{done}} / ${{total}}（${{total ? Math.round(done * 100 / total) : 0}}%）`;
  document.getElementById("bar").style.width = (total ? done * 100 / total : 0) + "%";

  const list = visibleItems();
  const panel = document.getElementById("panel");
  panel.replaceChildren();
  if (!list.length) {{
    panel.appendChild(el("div", {{ className: "hint" }}, "当前筛选下暂无条目。"));
    return;
  }}
  if (pos >= list.length) pos = list.length - 1;
  if (pos < 0) pos = 0;
  const row = list[pos];

  const meta = el("div", {{ className: "meta" }});
  meta.appendChild(el("span", {{ className: "tag" }}, `${{pos + 1}} / ${{list.length}}`));
  meta.appendChild(el("span", {{ className: "tag" }}, row.meeting_key));
  meta.appendChild(el("span", {{ className: "tag " + (row.predicted_category === "决定" ? "dec" : "act") }}, "提取类别：" + row.predicted_category));
  meta.appendChild(el("span", {{ className: "tag" }}, "ID：" + row.item_id));
  meta.appendChild(el("span", {{ className: "tag" }}, "片段：" + (row.segments || []).join(", ")));
  panel.appendChild(meta);

  panel.appendChild(el("div", {{ className: "cand" }}, row.text));

  const grid = el("div", {{ className: "labels" }});
  const current = getLabel(row);
  for (const lb of LABELS) {{
    const btn = el("button", {{ className: "label-btn" + (current === lb.id ? " active" : "") }});
    btn.appendChild(el("strong", null, `[${{lb.hotkey}}] ${{lb.name}} (${{lb.id}})`));
    btn.appendChild(el("span", null, lb.desc));
    btn.addEventListener("click", () => {{
      setEntry(row, {{ human_label: lb.id }});
      render();
    }});
    grid.appendChild(btn);
  }}
  panel.appendChild(grid);

  const noteWrap = el("div", {{ style: "margin-bottom:14px;" }});
  noteWrap.appendChild(el("div", {{ className: "hint", style: "margin-bottom:4px;" }}, "复核备注（可选，例如指出哪条重复或原文缺漏）："));
  const ta = el("textarea", {{ rows: 2, style: "width:100%;" }});
  ta.value = getNotes(row);
  ta.addEventListener("input", () => setEntry(row, {{ notes: ta.value }}));
  noteWrap.appendChild(ta);
  panel.appendChild(noteWrap);

  const evTitle = el("div", {{ style: "font-weight:600;margin-bottom:6px;" }}, `引用原文证据（${{(row.evidence || []).length}} 处）`);
  panel.appendChild(evTitle);
  const evList = el("div", {{ className: "ev-list" }});
  if (row.evidence && row.evidence.length) {{
    for (const ev of row.evidence_window || row.evidence) {{
      const box = el("div", {{ className: "ev-row" }});
      const st = ev.start !== undefined ? ev.start : ev.start_time;
      const en = ev.end !== undefined ? ev.end : ev.end_time;
      const span = (st !== undefined && en !== undefined) ? ` · ${{fmtTime(st)}}–${{fmtTime(en)}}` : "";
      const kind = ev.is_cited === false ? "相邻上下文" : "引用片段";
      box.appendChild(el("div", {{ className: "ev-head" }}, `${{kind}} #${{ev.index}}${{span}}`));
      box.appendChild(el("div", null, ev.text || ""));
      evList.appendChild(box);
    }}
  }} else {{
    evList.appendChild(el("div", {{ className: "warn" }}, "本表未附带原文文本，请对照原会议转写核查。"));
  }}
  panel.appendChild(evList);

  const nav = el("div", {{ className: "nav" }});
  const prevBtn = el("button", {{ disabled: pos === 0 }}, "← 上一条");
  prevBtn.addEventListener("click", () => {{ pos--; render(); }});
  const nextTodoBtn = el("button", null, "跳至下一条未标注");
  nextTodoBtn.addEventListener("click", () => {{
    const idx = list.findIndex((r, i) => i > pos && !getLabel(r));
    const wrap = idx >= 0 ? idx : list.findIndex(r => !getLabel(r));
    if (wrap >= 0) pos = wrap;
    render();
  }});
  const nextBtn = el("button", {{ disabled: pos >= list.length - 1 }}, "下一条 →");
  nextBtn.addEventListener("click", () => {{ pos++; render(); }});
  nav.appendChild(prevBtn);
  nav.appendChild(nextTodoBtn);
  nav.appendChild(nextBtn);
  panel.appendChild(nav);
}}

document.getElementById("reviewer").addEventListener("input", e => {{
  state.reviewer_id = e.target.value;
  persist();
}});
document.querySelectorAll("[data-filter]").forEach(btn => {{
  btn.addEventListener("click", () => {{
    filter = btn.dataset.filter;
    pos = 0;
    document.querySelectorAll("[data-filter]").forEach(b => b.classList.toggle("active", b === btn));
    render();
  }});
}});
document.getElementById("resetBtn").addEventListener("click", () => {{
  if (!confirm("确认清空本浏览器中的当前标注进度？")) return;
  state = {{ reviewer_id: "", items: {{}} }};
  persist();
  pos = 0;
  render();
}});
document.getElementById("exportBtn").addEventListener("click", () => {{
  const rid = (state.reviewer_id || "").trim();
  if (!rid) {{ alert("请先填写复核者 ID（reviewer_id）。"); return; }}
  const missing = SHEET.items.filter(r => !getLabel(r)).length;
  if (missing) {{
    alert(`还有 ${{missing}} 条未标注，请在“未标注”中完成后再导出。`);
    return;
  }}
  const out = Object.assign({{}}, SHEET, {{
    reviewer_id: rid,
    items: SHEET.items.map(r => Object.assign({{}}, r, {{
      human_label: getLabel(r),
      notes: getNotes(r),
    }})),
  }});
  const blob = new Blob([JSON.stringify(out, null, 2) + "\\n"], {{ type: "application/json;charset=utf-8" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `human-review-${{rid}}.json`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {{ URL.revokeObjectURL(a.href); a.remove(); }}, 500);
}});
document.addEventListener("keydown", e => {{
  const tag = (e.target && e.target.tagName) || "";
  if (tag === "INPUT" || tag === "TEXTAREA" || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
  const list = visibleItems();
  if (!list.length) return;
  if (e.key === "ArrowLeft" && pos > 0) {{ pos--; render(); }}
  else if (e.key === "ArrowRight" && pos < list.length - 1) {{ pos++; render(); }}
  else if (e.key.toLowerCase() === "u") {{
    const idx = list.findIndex((r, i) => i > pos && !getLabel(r));
    const wrap = idx >= 0 ? idx : list.findIndex(r => !getLabel(r));
    if (wrap >= 0) {{ pos = wrap; render(); }}
  }} else if (/^[1-6]$/.test(e.key)) {{
    const lb = LABELS[Number(e.key) - 1];
    if (lb) {{ setEntry(list[pos], {{ human_label: lb.id }}); render(); }}
  }}
}});
render();
</script>
</body>
</html>
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(page, encoding="utf-8")
    return output_path


def _norm_text(text: str) -> str:
    return re.sub(r"[^\w]", "", (text or "").casefold())


def _bg(text: str) -> set[str]:
    cleaned = _norm_text(text)
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)} if len(cleaned) >= 2 else set()


def _one_to_one_matches(texts: list[str], annotations: list[dict[str, Any]], check_fn) -> tuple[dict[int, int], list[int]]:
    edges = [[i for i, item in enumerate(annotations) if check_fn(txt, item["must_include"])] for txt in texts]
    matched_ref_to_out: dict[int, int] = {}

    def assign(out_idx: int, visited: set[int]) -> bool:
        for ref_idx in edges[out_idx]:
            if ref_idx in visited:
                continue
            visited.add(ref_idx)
            if ref_idx not in matched_ref_to_out or assign(matched_ref_to_out[ref_idx], visited):
                matched_ref_to_out[ref_idx] = out_idx
                return True
        return False

    for idx in range(len(texts)):
        assign(idx, set())
    matched_outs = set(matched_ref_to_out.values())
    unmatched_outs = [i for i in range(len(texts)) if i not in matched_outs]
    return matched_ref_to_out, unmatched_outs


def audit_checklist_gaps(report: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    """Produce an objective algorithmic triage breakdown of matched, missed, and unmatched items.

    Explicitly NOT a human annotation: unmatched items are separated into
    candidate duplicates (overlapping segments + high text overlap) and
    items requiring independent human semantic adjudication.
    """
    from scripts.evaluate_benchmark_v3 import check_item_match, norm as v3_norm

    specs = manifest.get("minutes_benchmark") or {}
    minutes_map = report.get("minutes") or {}
    if not specs or set(minutes_map) != set(specs):
        raise ValueError("Meeting keys must match the complete benchmark manifest.")
    summary: dict[str, dict[str, int]] = {
        "决定": {"reference": 0, "matched": 0, "missed": 0, "predicted": 0,
                 "unmatched": 0, "candidate_duplicate": 0, "needs_human_review": 0},
        "待办": {"reference": 0, "matched": 0, "missed": 0, "predicted": 0,
                 "unmatched": 0, "candidate_duplicate": 0, "needs_human_review": 0},
    }
    by_meeting: dict[str, Any] = {}

    for mkey, entry in sorted(minutes_map.items()):
        spec = specs[mkey]
        mins = entry.get("minutes")
        if not isinstance(mins, dict):
            raise ValueError(f"Missing minutes for {mkey}")
        m_detail: dict[str, Any] = {"missed_references": [], "unmatched_outputs": []}
        for cat, spec_key, opp_cat in (("决定", "decisions", "待办"), ("待办", "actions", "决定")):
            rows = mins.get(cat) or []
            texts = [r.get("text") or "" for r in rows]
            refs = spec.get(spec_key) or []
            opp_texts = [r.get("text") or "" for r in (mins.get(opp_cat) or [])]
            kp_texts = [r.get("text") or "" for r in (mins.get("要点") or [])]

            ref_to_out, unmatched_outs = _one_to_one_matches(texts, refs, check_item_match)
            st = summary[cat]
            st["reference"] += len(refs)
            st["matched"] += len(ref_to_out)
            st["missed"] += len(refs) - len(ref_to_out)
            st["predicted"] += len(rows)
            st["unmatched"] += len(unmatched_outs)

            for ridx, ref in enumerate(refs):
                if ridx in ref_to_out:
                    continue
                groups = ref["must_include"]
                in_opp = any(check_item_match(t, groups) for t in opp_texts)
                in_kp = any(check_item_match(t, groups) for t in kp_texts)
                best_partial = 0
                best_text = ""
                for t in texts + opp_texts + kp_texts:
                    cleaned = v3_norm(t)
                    hits = sum(1 for g in groups if any(v3_norm(term) in cleaned for term in g))
                    if hits > best_partial:
                        best_partial = hits
                        best_text = t
                m_detail["missed_references"].append({
                    "category": cat,
                    "ref_id": ref["id"],
                    "in_opposite_category": in_opp,
                    "in_key_points": in_kp,
                    "best_partial_groups": f"{best_partial}/{len(groups)}",
                    "best_partial_text": best_text,
                })

            overlap_pairs = set()
            for oidx in unmatched_outs:
                row = rows[oidx]
                r_segs = set(row.get("segments") or [])
                r_bg = _bg(row.get("text") or "")
                dup_of = []
                for j, other in enumerate(rows):
                    if j == oidx:
                        continue
                    o_segs = set(other.get("segments") or [])
                    shared = r_segs & o_segs
                    if not shared:
                        continue
                    jaccard = len(shared) / max(1, len(r_segs | o_segs))
                    o_bg = _bg(other.get("text") or "")
                    min_bg = min(len(r_bg), len(o_bg))
                    bc = (len(r_bg & o_bg) / min_bg) if min_bg else 0.0
                    if (len(shared) >= 2 or jaccard >= 0.4) and bc >= 0.55:
                        overlap_pairs.add(tuple(sorted((oidx, j))))
                        dup_of.append({
                            "index": j,
                            "text": other.get("text") or "",
                            "shared_segments": sorted(shared),
                            "bigram_containment": round(bc, 3),
                        })
                tag = "candidate_duplicate" if dup_of else "needs_human_review"
                st[tag] += 1
                m_detail["unmatched_outputs"].append({
                    "index": oidx,
                    "category": cat,
                    "text": row.get("text") or "",
                    "segments": sorted(r_segs),
                    "triage": tag,
                    "duplicate_candidates": dup_of,
                })
            st["unique_overlap_pairs"] = st.get("unique_overlap_pairs", 0) + len(overlap_pairs)
        by_meeting[mkey] = m_detail

    return {
        "method": "algorithmic_triage_not_human_review",
        "summary": summary,
        "by_meeting": by_meeting,
        "note": "candidate_duplicate 统计有重叠提示的未匹配条目，unique_overlap_pairs 按会议和类别统计无向配对。所有未匹配条目均需人工判断。",
    }
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_exp = sub.add_parser("export", help="Export a blinded review worksheet from a V3 report JSON.")
    p_exp.add_argument("report", type=Path)
    p_exp.add_argument("output", type=Path)
    p_exp.add_argument("--seed", type=int, default=42)
    p_exp.add_argument("--sources", type=Path, help="Local JSON mapping meeting keys to ordered transcript segments.")

    p_html = sub.add_parser("render-html", help="Render an offline HTML workbench from a blinded review sheet.")
    p_html.add_argument("sheet", type=Path)
    p_html.add_argument("output", type=Path)
    p_html.add_argument("--title", default="ConferenceAssistant 双人盲评标注台")

    p_gap = sub.add_parser("audit-gaps", help="Break down missed references and unmatched outputs (algorithmic triage).")
    p_gap.add_argument("report", type=Path)
    p_gap.add_argument("--manifest", type=Path, default=Path("eval_data/benchmark_v3.json"))
    p_gap.add_argument("--output", type=Path, default=None)

    p_score = sub.add_parser("score", help="Score two completed independent human review worksheets.")
    p_score.add_argument("first", type=Path)
    p_score.add_argument("second", type=Path)
    p_score.add_argument("--output", type=Path, default=None)

    args = parser.parse_args()
    if args.cmd == "export":
        sources = json.loads(args.sources.read_text("utf-8")) if args.sources else None
        sheet = export_blind_sheet(args.report, args.output, seed=args.seed, sources=sources)
        print(f"Exported {len(sheet['items'])} blinded items to {args.output}")
    elif args.cmd == "render-html":
        sheet = json.loads(args.sheet.read_text(encoding="utf-8"))
        out = render_review_html(sheet, args.output, title=args.title)
        print(f"Rendered offline HTML review workbench to {out}")
    elif args.cmd == "audit-gaps":
        gap = audit_checklist_gaps(
            json.loads(args.report.read_text(encoding="utf-8")),
            json.loads(args.manifest.read_text(encoding="utf-8")),
        )
        text = json.dumps(gap, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text + "\n", encoding="utf-8")
        print(text)
    else:
        summary = score_double_blind(
            json.loads(args.first.read_text(encoding="utf-8")),
            json.loads(args.second.read_text(encoding="utf-8")),
        )
        text = json.dumps(summary, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text + "\n", encoding="utf-8")
        print(text)


if __name__ == "__main__":
    main()
