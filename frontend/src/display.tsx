import { useRef } from "react";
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
  const sources = answer.sources || [];
  function reveal(i: number) {
    const el = refs.current[i];
    if (el) {
      el.open = true;
      el.scrollIntoView({ block: "nearest", behavior: "smooth" });
      el.querySelector("summary")?.focus({ preventScroll: true });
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
      {sources.length > 0 && <h3 className="sources">引用原文</h3>}
      {sources.map((s, i) => (
        <details
          key={s.chunk_id + i}
          ref={(el) => {
            refs.current[i] = el;
          }}
        >
          <summary>
            {i + 1} · {titleOf(s.meeting_name || meeting)}
            {s.speaker_id && " · " + voice(s.speaker_id)}
            {s.start_time != null &&
              s.end_time != null &&
              " · " + clock(s.start_time) + " – " + clock(s.end_time)}
            {s.line_start != null && ` · 第 ${s.line_start}${s.line_end && s.line_end > s.line_start ? `–${s.line_end}` : ""} 行`}
          </summary>
          <p>{readable(s.content)}</p>
          {openAudio && s.audio_task_id && s.start_time != null && (
            <button className="link citation-audio" onClick={() => openAudio(s.meeting_id, {
              taskId: s.audio_task_id!,
              start: s.start_time!,
            })}>
              跳到录音 {clock(s.start_time)}
            </button>
          )}
        </details>
      ))}
    </>
  );
}
