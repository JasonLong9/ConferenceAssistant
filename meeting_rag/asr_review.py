"""Review small, independently decoded Chinese term alternatives in context."""

import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from functools import lru_cache

from .audio_speakers import AudioWindowReader, decode, suspicious_text


REVIEW_CUES = re.compile(r"请|請|负责|負責|责任|責任|提交|发送|發送|报告|報告|调查|調查|决定|決定|安排|计划|計劃|措施|问题|問題|筹备|委员会|委員|小组|小組|部门|部門|单位|單位|工作|准备|準備|完成|表决|表決|议案|議案|审议|審議|通过|通過|主席|先生|女士|品牌|商品|销售|銷售|[\u4e00-\u9fff]{2,6}部")
PROTECTED = re.compile(r"不|没|未|无|否|同意|通过|取消|解除|列管|继续|停止|批准|备查")
_CLOSURE_CUE = re.compile(r"各[項项].{0,5}(?:建議|建议)|(?:相關|相关).{0,5}(?:建議|建议)|"
                          r"(?:本案|這案|这案|這一案|这一案).{0,10}(?:報告|报告)|"
                          r"(?:現在|现在|今天).{0,6}(?:就|予)")
_ACTION_PHRASE = re.compile(r"讨论|提交|提案|落实|办理|汇报|研究|完成|整理|批准|通过|备查|列管|下次报告")
_ENTITY_PHRASE = re.compile(r"小组|委员会|办公室|部门|单位|局|处|方案|计划|报告|议案|指标|建议")


@lru_cache(maxsize=1)
def _simplifier():
    try:
        from opencc import OpenCC
        return OpenCC("t2s")
    except ImportError:
        return None


@lru_cache(maxsize=8192)
def _canonical_character(char):
    converter = _simplifier()
    value = converter.convert(char) if converter else char
    return value if len(value) == 1 else char


def _canonical(text):
    return "".join(_canonical_character(char) for char in text)


def term_alternatives(original, independent, *, allow_edges=False, allow_length_changes=False):
    """Only offer short substitutions heard by the other decoder, with matching context."""
    positions = [i for i, char in enumerate(original) if char.isalnum()]
    original_chars = "".join(original[i] for i in positions)
    independent_chars = "".join(char for char in independent if char.isalnum())
    first, second = _canonical(original_chars), _canonical(independent_chars)
    matcher = SequenceMatcher(None, first, second, autojunk=False)
    if matcher.ratio() < 0.7:
        return []
    operations = matcher.get_opcodes()
    proposals = []
    for index, (tag, a, b, c, d) in enumerate(operations):
        same_length = tag == "replace" and 1 <= b - a == d - c <= 4
        length_change = (allow_length_changes and tag in {"replace", "insert", "delete"} and
                         max(b - a, d - c) <= 4 and 1 <= abs((b - a) - (d - c)) <= 2)
        if not same_length and not length_change:
            continue
        before = operations[index - 1] if index else None
        after = operations[index + 1] if index + 1 < len(operations) else None
        anchors = [op[2] - op[1] if op and op[0] == "equal" else 0 for op in (before, after)]
        interior = min(anchors) >= 1 and sum(anchors) >= 4
        edge = allow_edges and (a == 0 or b == len(first)) and max(anchors) >= 6
        if length_change and min(anchors) < 3:
            continue
        if not (interior or edge):
            continue
        old, new = first[a:b], second[c:d]
        if (not re.fullmatch(r"[\u4e00-\u9fff]+", old + new)
                or re.search(r"[零〇一二三四五六七八九十百千万亿两兩]", old + new)):
            continue
        # A term adjacent to a negation can be repaired if the polarity and
        # resolution words themselves are unchanged.
        before_terms = PROTECTED.findall(first[max(0, a - 4):b + 4])
        after_terms = PROTECTED.findall(second[max(0, c - 4):d + 4])
        if PROTECTED.search(old + new) or before_terms != after_terms:
            continue
        left = positions[a]
        right = positions[b - 1] + 1 if a != b else left
        if original[left:right] == original_chars[a:b]:
            proposals.append((left, right, independent_chars[c:d]))
    return proposals


def shared_closure_phrase(first, second):
    """Return only mutually recognized phrases, leaving disagreement explicit.

    The two readings can have different word boundaries. A short institution
    name alone is insufficient: an agreed action and subject must occur close
    together, and the two versions must agree on polarity and numbers.
    """
    a, b = (_canonical(re.sub(r"[^一-鿿0-9]", "", value)) for value in (first, second))
    if not a or not b:
        return ""
    groups = []
    for block in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        if block.size < 2:
            continue
        if groups and (block.a - groups[-1][-1].a - groups[-1][-1].size <= 6
                       and block.b - groups[-1][-1].b - groups[-1][-1].size <= 6):
            groups[-1].append(block)
        else:
            groups.append([block])
    candidates = []
    critical = re.compile(r"不|没|未|无|否|同意|通过|取消|解除|列管|继续|停止|批准|备查|[0-9零〇一二三四五六七八九十百千万亿]")
    for group in groups:
        first_block, last = group[0], group[-1]
        left = a[max(0, first_block.a - 3):last.a + last.size + 3]
        right = b[max(0, first_block.b - 3):last.b + last.size + 3]
        if critical.findall(left) != critical.findall(right):
            continue
        parts = [a[block.a:block.a + block.size] for block in group]
        if sum(map(len, parts)) < 6 or max(map(len, parts)) < 4:
            continue
        text = "…".join(parts)
        if _ACTION_PHRASE.search(text) and _ENTITY_PHRASE.search(text):
            candidates.append((sum(map(len, parts)), text))
    return max(candidates, default=(0, ""))[1]


def recover_contextual_closures(path, rows, recognize, verify):
    """Recover missed closure phrases using two independent audio readings.

    Keep the original rows, supplement only corroborated material within a
    bounded audio interval. Trigger on explicit agenda/closing expressions
    followed by fragmentary transcription or a gap.
    """
    reader = AudioWindowReader(path)
    additions = []
    last_end = -1.0
    for index, row in enumerate(rows):
        if not _CLOSURE_CUE.search(row.get("text", "")) or row.get("end") is None:
            continue
        following = [r for r in rows[index + 1:index + 5] if r.get("start") is not None and r.get("end") is not None]
        if len(following) < 2:
            continue
        if not any(len(re.sub(r"[^\w]", "", r["text"])) <= 5 for r in following):
            continue
        start = max(0, row["end"] - 0.5)
        end = min(start + 14, following[min(2, len(following) - 1)]["end"] + 0.5)
        if start < last_end or end - start < 2:
            continue
        broad_start = max(0, min(row["start"], start) - 2)
        try:
            narrow = reader.read(start, end)
            broad = reader.read(broad_start, end + 1.5)
            candidate = recognize(narrow).strip()
            other = verify(broad, candidate).strip()
        except Exception as exc:
            logging.getLogger(__name__).warning("Closure audio review unavailable (%s)", type(exc).__name__)
            continue
        agreed = "" if suspicious_text(candidate) or suspicious_text(other) else shared_closure_phrase(candidate, other)
        if not agreed:
            # Recognition can change when a word starts exactly on a decode
            # boundary. Recheck once with a slightly shifted independent window.
            aligned_start, aligned_end = math.ceil(start), math.ceil(end)
            if aligned_end - aligned_start < 2:
                continue
            try:
                shifted = reader.read(aligned_start, aligned_end)
                alternate = recognize(shifted).strip()
                if not suspicious_text(alternate) and not suspicious_text(other):
                    agreed = shared_closure_phrase(alternate, other)
                    if agreed:
                        start, end, narrow = aligned_start, aligned_end, shifted
            except Exception as exc:
                logging.getLogger(__name__).warning("Shifted closure review unavailable (%s)", type(exc).__name__)
        if not agreed:
            continue
        # A confirmation already in the surrounding transcript is not a new row.
        existing = _canonical(re.sub(r"[^\w]", "", "".join(r["text"] for r in [row, *following])))
        parts = agreed.split("…")
        if all(part in existing for part in parts):
            continue
        actual_end = min(end, start + len(narrow) / 16000)
        if actual_end - start < 2:
            continue
        additions.append({"start": start, "end": actual_end, "text": agreed,
                          "speaker_id": "Unknown", "recovered_from_context": True})
        last_end = actual_end
    return sorted([*rows, *additions], key=lambda row: (row["start"], row["end"]))


def review_contextual_terms(path, rows, recognize, client, verify=None, *, hotwords=""):
    """Keep the initial text except for literal alternatives verified in their context."""
    candidates = []
    glossary = [_canonical(word) for word in hotwords.split("、") if word]
    reader = AudioWindowReader(path, decoder=decode)
    for index, row in enumerate(rows):
        text = row["text"]
        if not REVIEW_CUES.search(text) or not 1 <= row["end"] - row["start"] <= 20 or row.get("recovered_from_gap"):
            continue
        try:
            audio = reader.read(row["start"], row["end"])
            alternative = recognize(audio).strip()
        except Exception as exc:
            logging.getLogger(__name__).warning("Term audio recheck unavailable (%s)", type(exc).__name__)
            continue
        if not alternative or suspicious_text(alternative):
            continue
        proposals = term_alternatives(text, alternative)
        if verify:
            edge_candidates = [proposal for proposal in term_alternatives(text, alternative, allow_edges=True) if proposal not in proposals]
            if glossary:
                # Additional length-changing candidates must recover a supplied name,
                # never expand the blind review or rewrite ordinary spoken content.
                for start, end, word in term_alternatives(text, alternative, allow_edges=True, allow_length_changes=True):
                    proposal = (start, end, word)
                    revised = _canonical(text[:start] + word + text[end:])
                    if (proposal not in proposals and proposal not in edge_candidates and
                            any(term in revised and term not in _canonical(text) for term in glossary)):
                        edge_candidates.append(proposal)
            if edge_candidates:
                try:
                    alternate = verify(audio, alternative)
                    verified = {(a, b, _canonical(word)) for a, b, word in term_alternatives(text, alternate, allow_edges=True, allow_length_changes=bool(glossary))}
                    proposals.extend((a, b, word) for a, b, word in edge_candidates
                                     if (a, b, _canonical(word)) in verified)
                except Exception as exc:
                    logging.getLogger(__name__).warning("Boundary term review unavailable (%s)", type(exc).__name__)
        for start, end, replacement in proposals:
            candidates.append((index, start, end, replacement))
    if not candidates:
        return rows

    prompt = ("你正在核对两个本地语音模型对同一段真实音频的短词识别差异。"
              "只在上下文明确表明候选词更准确、原词是明显同音误识别时选该编号。"
              "两种表述都可能成立、无法确认的人名/机构名、普通口语差异、语气词及事实含义不确定时保留原词。"
              "可以核对会议机构、专用术语、职务、品牌或材料名称；涉及表决语义时确保原有否定、结果、数字不变。"
              "候选出现一两个字增减时，只有明确属于专有名称或固定术语的漏字、多字才选择；普通语句增删一律保留原文。"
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
