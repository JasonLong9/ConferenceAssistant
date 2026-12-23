import { useRef, useState } from "react";
import { Spark } from "./Artwork";
import type { AudioLocation, Workspace } from "./useWorkspace";

export function voice(id?: string | null) {
  if (!id || /unknown/i.test(id)) return "发言";
  const number = id.match(/(?:speaker|说话人)[ _-]*(\d+)/i);
  return number ? "发言人 " + number[1] : readable(id);
}

export function readable(value: string) {
  return value
    .replace(/(?:\d+:)?\bSpeaker[_ -]?(\d+)\b/gi, "发言人 $1")
    .replace(/\bSpeaker\b/gi, "发言人")
    .replace(/\bUnknown\b/gi, "未区分")
    .replace(/\b[a-f0-9]{64}\b/gi, "")
    .replace(/\[\s*\]/g, "")
    .replace(/^#+\s*/gm, "")
    .replace(/\*\*([^*\n]+)\*\*/g, "$1")
    .replace(/\uFFFD+/g, "…");
}

export function titleOf(value: string) {
  return (
    readable(value).replace(
      /^E2E-Audio-(\d{13})$/,
      (_, n) =>
        "联调录音 · " +
        new Date(+n).toLocaleString("zh-CN", {
          month: "numeric",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
        }),
    ) || "未命名会议"
  );
}

export function clock(time: number) {
  const seconds = Math.max(0, Math.floor(time));
  const parts = [Math.floor(seconds / 60) % 60, seconds % 60];
  if (seconds >= 3600) parts.unshift(Math.floor(seconds / 3600));
  return parts.map((n) => String(n).padStart(2, "0")).join(":");
}

// Keep the original line numbers so existing notes continue to point at their source.
export function transcriptLines(lines: string[]) {
  const timing = /^((?:\d{2,}:)?\d{2}:\d{2})[.,]\d{3}\s+-->\s+(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3}/;
  const timestamps = lines.map((line) => timing.exec(line.trim())?.[1]);
  const subtitles = timestamps.some(Boolean);
  const numbered = /^\d+$/.test(lines[0]?.trim() || "") && !!timestamps[1];
  return lines.flatMap((line, index) => {
    if (subtitles && (timestamps[index] || (index === 0 && /^WEBVTT\b/.test(line.trim()))
        || (timestamps[index + 1] && /^\d+$/.test(line.trim()) && (numbered || !index || !lines[index - 1].trim())))) {
      return [];
    }
    const time = subtitles ? timestamps[index - 1] : undefined;
    return [{ index, time, text: readable(line) }];
  });
}

export function ResponseText({
  answer,
  meeting,
  openAudio,
}: {
  answer: NonNullable<Workspace["answer"]>;
  meeting: string;
  openAudio?: (meetingId: string, location: AudioLocation) => void;
}) {
  const refs = useRef<(HTMLDetailsElement | null)[]>([]);
  const [expanded, setExpanded] = useState(false);
  const sources = answer.sources || [];
  function reveal(i: number) {
    const el = refs.current[i];
    if (el) {
      if (i >= 3) setExpanded(true);
      el.open = true;
      requestAnimationFrame(() => {
        el.scrollIntoView({ block: "center", behavior: "smooth" });
        el.querySelector("summary")?.focus({ preventScroll: true });
      });
    }
  }
  return (
    <>
      <div className="answer">
        <Spark />
        <div>
          {answer.answer.split(/(\[[^\]\n]+\])/g).map((piece, i) => {
            const n = piece.startsWith("[")
              ? sources.findIndex((s) => s.chunk_id === piece.slice(1, -1))
              : -1;
            if (n === -1) return readable(piece);
            return (
              <button key={i} className="cite" aria-label={"查看出处 " + (n + 1)} onClick={() => reveal(n)}>
                {n + 1}
              </button>
            );
          })}
        </div>
      </div>
      {sources.length > 0 && <h3 className="sources">回答出处 · {sources.length} 处</h3>}
      {sources.map((s, i) => (
        <details
          hidden={!expanded && i >= 3}
          key={s.chunk_id + i}
          ref={(el) => {
            refs.current[i] = el;
          }}
        >
          <summary>
            {i + 1} · {titleOf(s.meeting_name || meeting)}
            {s.source_type === "decision_graph" && " · 知识库记录（未核对原文）"}
            {s.source_type === "decision_graph_excerpt" && " · 原文摘录"}
            {s.speaker_id && " · " + voice(s.speaker_id)}
            {s.start_time != null &&
              s.end_time != null &&
              " · " + clock(s.start_time) + " – " + clock(s.end_time)}
            {s.line_start != null && ` · 第 ${s.line_start}${s.line_end && s.line_end > s.line_start ? `–${s.line_end}` : ""} 行`}
          </summary>
          <p>{s.start_time != null ? readable(s.content) : transcriptLines(s.content.split("\n"))
            .map((line) => line.time ? line.time + "  " + line.text : line.text).join("\n")}</p>
          {openAudio && s.audio_task_id && s.start_time != null && (
            <button className="link citation-audio" onClick={() => openAudio(s.meeting_id, {
              taskId: s.audio_task_id!,
              start: s.start_time!,
            })}>
              跳到录音 {clock(s.start_time)}
            </button>
          )}
          {openAudio && s.task_id && s.line_start != null && (
            <button className="link citation-audio" onClick={() => openAudio(s.meeting_id, {
              taskId: s.task_id!,
              line: s.line_start!,
            })}>定位原文</button>
          )}
        </details>
      ))}
      {sources.length > 3 && <button className="link more-sources" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>
        {expanded ? "收起更多出处" : "查看其余 " + (sources.length - 3) + " 处原文"}
      </button>}
    </>
  );
}
