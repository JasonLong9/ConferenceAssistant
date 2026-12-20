"""Zero-dependency Word (.docx) and headless-browser PDF exporters for meetings."""

from __future__ import annotations

import html
import io
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape

SECTION_TITLES = (("要点", "核心要点"), ("决定", "会议决定"), ("待办", "待办事项"))


def _format_clock(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _format_created(created_at: Optional[float]) -> str:
    if not created_at:
        return datetime.now().strftime("%Y-%m-%d %H:%M")
    return datetime.fromtimestamp(created_at).strftime("%Y-%m-%d %H:%M")


def _source_labels(indices: list[int], segments: list[dict[str, Any]]) -> str:
    labels = []
    for idx in indices[:4]:
        if isinstance(idx, int) and 0 <= idx < len(segments):
            start = segments[idx].get("start")
            labels.append(_format_clock(start) if start is not None else f"第{idx + 1}段")
    return f" [{', '.join(labels)}]" if labels else ""


def _paragraph_xml(text: str, *, style: str = "Normal", bold: bool = False, bullet: bool = False) -> str:
    content = ("• " + text) if bullet else text
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    ppr = f"<w:pPr><w:pStyle w:val=\"{style}\"/></w:pPr>" if style != "Normal" else ""
    return (
        f"<w:p>{ppr}<w:r>{rpr}"
        f"<w:t xml:space=\"preserve\">{escape(content)}</w:t>"
        f"</w:r></w:p>"
    )


def export_docx(
    meeting_name: str,
    payload: dict[str, Any],
    *,
    created_at: Optional[float] = None,
    include_transcript: bool = False,
) -> bytes:
    """Build a valid OOXML .docx document with full Unicode/Chinese support."""
    segments = payload.get("segments") or []
    minutes = payload.get("minutes") or {}
    parts = [
        _paragraph_xml(meeting_name, style="Title", bold=True),
        _paragraph_xml(
            f"生成时间：{_format_created(created_at)}  ·  原文段数：{len(segments)}  ·  "
            f"来源类型：{'AI 纪要' if payload.get('summary_kind') == 'ai' else '摘录'}"
        ),
    ]
    has_sections = False
    for key, label in SECTION_TITLES:
        items = minutes.get(key) or []
        if not items:
            continue
        has_sections = True
        parts.append(_paragraph_xml(label, style="Heading1", bold=True))
        for item in items:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            refs = item.get("segments") if isinstance(item.get("segments"), list) else []
            suffix = "（人工补充，未核验原文）" if item.get("manual") else _source_labels(refs, segments)
            parts.append(_paragraph_xml(text + suffix, bullet=True))
    if not has_sections and payload.get("summary"):
        parts.append(_paragraph_xml("会议摘要", style="Heading1", bold=True))
        for line in str(payload["summary"]).splitlines():
            if line.strip():
                parts.append(_paragraph_xml(line.strip()))
    if include_transcript and segments:
        parts.append(_paragraph_xml("会议原文", style="Heading1", bold=True))
        for seg in segments:
            text = str(seg.get("text") or "").strip()
            if not text:
                continue
            prefix_items = []
            if seg.get("start") is not None:
                prefix_items.append(_format_clock(seg["start"]))
            if seg.get("speaker_id") and seg["speaker_id"] != "Unknown":
                prefix_items.append(str(seg["speaker_id"]))
            prefix = f"[{' · '.join(prefix_items)}] " if prefix_items else ""
            parts.append(_paragraph_xml(prefix + text))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "".join(parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080"/></w:sectPr>'
        "</w:body></w:document>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei"/>'
        '<w:sz w:val="21"/><w:szCs w:val="21"/>'
        '</w:rPr></w:rPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:pPr><w:spacing w:after="100" w:line="320" w:lineRule="auto"/></w:pPr>'
        '</w:style>'
        '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>'
        '<w:pPr><w:spacing w:before="0" w:after="120"/></w:pPr>'
        '<w:rPr><w:b/><w:sz w:val="36"/><w:szCs w:val="36"/><w:color w:val="202238"/></w:rPr>'
        '</w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
        '<w:pPr><w:spacing w:before="240" w:after="100"/></w:pPr>'
        '<w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/><w:color w:val="4E40A9"/></w:rPr>'
        '</w:style>'
        "</w:styles>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("word/styles.xml", styles_xml)
        archive.writestr("word/_rels/document.xml.rels", doc_rels)
    return buffer.getvalue()


def _render_html(
    meeting_name: str,
    payload: dict[str, Any],
    *,
    created_at: Optional[float] = None,
    include_transcript: bool = False,
) -> str:
    segments = payload.get("segments") or []
    minutes = payload.get("minutes") or {}
    blocks = []
    for key, label in SECTION_TITLES:
        items = minutes.get(key) or []
        if not items:
            continue
        li_html = "".join(
            f"<li>{html.escape(str(item.get('text') or '').strip())}"
            f"<span class='ref'>{html.escape('（人工补充，未核验原文）' if item.get('manual') else _source_labels(item.get('segments') if isinstance(item.get('segments'), list) else [], segments))}</span></li>"
            for item in items
            if str(item.get("text") or "").strip()
        )
        blocks.append(f"<h2>{html.escape(label)}</h2><ul>{li_html}</ul>")
    if not blocks and payload.get("summary"):
        paras = "".join(
            f"<p>{html.escape(line.strip())}</p>"
            for line in str(payload["summary"]).splitlines()
            if line.strip()
        )
        blocks.append(f"<h2>会议摘要</h2>{paras}")
    if include_transcript and segments:
        rows = []
        for seg in segments:
            text = str(seg.get("text") or "").strip()
            if not text:
                continue
            meta = []
            if seg.get("start") is not None:
                meta.append(_format_clock(seg["start"]))
            if seg.get("speaker_id") and seg["speaker_id"] != "Unknown":
                meta.append(str(seg["speaker_id"]))
            badge = f"<span class='meta'>{html.escape(' · '.join(meta))}</span>" if meta else ""
            rows.append(f"<p class='seg'>{badge}{html.escape(text)}</p>")
        blocks.append(f"<h2>会议原文</h2>{''.join(rows)}")
    meta_line = (
        f"生成时间：{_format_created(created_at)} · 原文段数：{len(segments)} · "
        f"来源：{'AI 纪要' if payload.get('summary_kind') == 'ai' else '摘录'}"
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(meeting_name)}</title>
<style>
  @page {{ size: A4; margin: 16mm 15mm; }}
  body {{ font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif; color: #202238; font-size: 11pt; line-height: 1.65; }}
  h1 {{ font-size: 20pt; margin: 0 0 6pt; color: #202238; }}
  .sub {{ font-size: 9.5pt; color: #676b84; margin-bottom: 16pt; padding-bottom: 10pt; border-bottom: 1px solid #dedfeb; }}
  h2 {{ font-size: 13pt; color: #4e40a9; margin: 16pt 0 8pt; }}
  ul {{ margin: 0; padding-left: 18pt; }}
  li {{ margin-bottom: 5pt; }}
  .ref {{ color: #6d5ce7; font-size: 9pt; }}
  .seg {{ margin: 0 0 6pt; font-size: 10pt; }}
  .meta {{ display: inline-block; min-width: 68pt; color: #676b84; font-size: 9pt; margin-right: 6pt; }}
</style></head>
<body>
  <h1>{html.escape(meeting_name)}</h1>
  <div class="sub">{html.escape(meta_line)}</div>
  {''.join(blocks)}
</body></html>"""


def _find_browser() -> Optional[str]:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if Path(path).is_file():
            return path
    for name in ("google-chrome", "chromium", "chromium-browser", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def export_pdf(
    meeting_name: str,
    payload: dict[str, Any],
    *,
    created_at: Optional[float] = None,
    include_transcript: bool = False,
) -> bytes:
    """Render styled Chinese meeting minutes to PDF via local headless Chrome/Edge."""
    browser = _find_browser()
    if not browser:
        raise RuntimeError("PDF export browser unavailable")
    markup = _render_html(
        meeting_name, payload, created_at=created_at, include_transcript=include_transcript
    )
    with tempfile.TemporaryDirectory(prefix="ca-pdf-") as tmp:
        root = Path(tmp)
        html_path = root / "meeting.html"
        pdf_path = root / "meeting.pdf"
        profile_dir = root / "profile"
        profile_dir.mkdir(exist_ok=True)
        html_path.write_text(markup, encoding="utf-8")
        subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                f"--user-data-dir={profile_dir}",
                "--no-pdf-header-footer",
                f"--print-to-pdf={pdf_path}",
                html_path.as_uri(),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
            raise RuntimeError("PDF export produced empty file")
        return pdf_path.read_bytes()
