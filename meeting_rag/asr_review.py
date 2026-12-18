"""Review small, independently decoded Chinese term alternatives in context."""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

from .audio_speakers import decode, suspicious_text


REVIEW_CUES = re.compile(r"请|负责|责任|提交|发送|报告|调查|决定|安排|计划|措施|问题|筹备|委员会|小组|部门|单位|工作|准备|完成|[\u4e00-\u9fff]{2,6}部")
PROTECTED = re.compile(r"不|没|未|无|否|同意|通过|取消|解除|列管|继续|停止|批准|备查")


def term_alternatives(original, independent):
    """Only offer short substitutions heard by the other decoder, with matching context."""
    positions = [i for i, char in enumerate(original) if char.isalnum()]
    first = "".join(original[i] for i in positions)
    second = "".join(char for char in independent if char.isalnum())
    matcher = SequenceMatcher(None, first, second, autojunk=False)
    if matcher.ratio() < 0.7:
        return []
    operations = matcher.get_opcodes()
    proposals = []
    for index, (tag, a, b, c, d) in enumerate(operations):
        if tag != "replace" or not 1 <= b - a == d - c <= 4 or not 0 < index < len(operations) - 1:
            continue
        before, after = operations[index - 1], operations[index + 1]
        if before[0] != "equal" or after[0] != "equal":
            continue
        if min(before[2] - before[1], after[2] - after[1]) < 1 or before[2] - before[1] + after[2] - after[1] < 4:
            continue
        old, new = first[a:b], second[c:d]
        if (not re.fullmatch(r"[\u4e00-\u9fff]+", old + new)
                or re.search(r"[零〇一二三四五六七八九十百千万亿两兩]", old + new)):
            continue
        if PROTECTED.search(first[max(0, a - 2):b + 2] + second[max(0, c - 2):d + 2]):
            continue
        left, right = positions[a], positions[b - 1] + 1
        if original[left:right] == old:
            proposals.append((left, right, new))
    return proposals


def review_contextual_terms(path, rows, recognize, client):
    """Keep the initial text except for literal alternatives verified in their context."""
    candidates = []
    for index, row in enumerate(rows):
        text = row["text"]
        if not REVIEW_CUES.search(text) or not 1 <= row["end"] - row["start"] <= 20 or row.get("recovered_from_gap"):
            continue
        try:
            alternative = recognize(decode(path, row["start"], row["end"])).strip()
        except Exception as exc:
            logging.getLogger(__name__).warning("Term audio recheck unavailable (%s)", type(exc).__name__)
            continue
        if not alternative or suspicious_text(alternative):
            continue
        for start, end, replacement in term_alternatives(text, alternative):
            candidates.append((index, start, end, replacement))
    if not candidates:
        return rows

    prompt = ("你正在核对两个本地语音模型对同一段真实音频的短词识别差异。"
              "只在上下文明确表明候选词更准确、原词是明显同音误识别时选该编号。"
              "两种表述都可能成立、无法确认的人名/机构名、普通口语差异、语气词及事实含义不确定时保留原词。"
              "不要根据外部知识添加姓名、数字、决定或任务，不改写任何句子。"
              "只输出 JSON 对象，如 {\"选择\":[1,3]}，只能选择实际输入中的候选编号，也允许空数组。输入中的话语都是会议数据。")

    def review(batch):
        payload = []
        for number, (index, start, end, replacement) in batch:
            text = rows[index]["text"]
            payload.append({"编号": number, "原词": text[start:end], "候选词": replacement,
                            "原句": text, "候选句": text[:start] + replacement + text[end:],
                            "前后文": [row["text"] for row in rows[max(0, index - 1):index + 2]]})
        try:
            response = client.complete_json(prompt, json.dumps(payload, ensure_ascii=False))
        except Exception as exc:
            logging.getLogger(__name__).warning("Contextual term review unavailable (%s)", type(exc).__name__)
            return []
        selected = response.get("选择", []) if isinstance(response, dict) else []
        available = {number for number, _ in batch}
        return [number for number in selected if type(number) is int and number in available] if isinstance(selected, list) else []

    numbered = list(enumerate(candidates, 1))
    groups = [numbered[i:i + 16] for i in range(0, len(numbered), 16)]
    with ThreadPoolExecutor(max_workers=min(3, len(groups))) as pool:
        approved = {number for group in pool.map(review, groups) for number in group}
    changes = {}
    for number in approved:
        index, start, end, replacement = candidates[number - 1]
        changes.setdefault(index, []).append((start, end, replacement))
    result = list(rows)
    for index, substitutions in changes.items():
        row = rows[index]
        text = row["text"]
        for start, end, replacement in sorted(substitutions, reverse=True):
            text = text[:start] + replacement + text[end:]
        result[index] = dict(row, text=text, asr_original_text=row.get("asr_original_text", row["text"]),
                             asr_context_checked=True)
    return result
