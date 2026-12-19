import { useEffect, useRef, useState } from "react";
import { Alert, Button, Input, Spin, Popconfirm } from "antd";
import {
  AudioOutlined,
  FileTextOutlined,
  MessageOutlined,
  PlayCircleOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import { Spark } from "./Artwork";
import { clock, readable, titleOf, voice } from "./display";
import type { AudioLocation, Workspace } from "./useWorkspace";

type Segment = { text: string; start?: number; end?: number; speaker_id?: string; recovered_from_overlap?: boolean };
type Note = { text: string; segments: number[] };
type Result = {
  meeting_id: string;
  segments: Segment[];
  transcript: string;
  summary: string;
  summary_kind?: string;
  minutes?: Record<string, Note[]>;
  minutes_coverage?: { incomplete: number[][] };
  has_audio: boolean;
};
type Task = { task_id: string; created_at: number };

export function MeetingDetail({ w, id, ask, audioLocation }: {
  w: Workspace;
  id: string;
  ask: () => void;
  audioLocation?: AudioLocation;
}) {
  const [result, setResult] = useState<Result>();
  const [task, setTask] = useState<Task>();
  const [missing, setMissing] = useState("");
  const [url, setUrl] = useState("");
  const [mediaError, setMediaError] = useState(false);
  const [filter, setFilter] = useState("");
  const [creating, setCreating] = useState(false);
  const [notice, setNotice] = useState("");
  const [showAllHighlights, setShowAllHighlights] = useState(false);
  async function createNotes(regenerate = false) {
    if (!task || creating) return;
    setCreating(true);
    setNotice("");
    try {
      const r = await w.request("/api/process/tasks/" + encodeURIComponent(task.task_id) + "/minutes" + (regenerate ? "?regenerate=true" : ""), {
        method: "POST",
      });
      if (!r.ok) throw Error();
      const updated = await r.json();
      setResult((old) => (old ? { ...old, ...updated } : old));
      if (updated.minutes_coverage?.incomplete?.length) setNotice("仍有部分录音未整理，可查看原文核对。");
    } catch {
      setNotice(regenerate ? "本次整理未完成，已有纪要仍可查看。" : "AI 暂时无法生成纪要，原文和摘录已保留。");
    } finally {
      setCreating(false);
    }
  }
  const [active, setActive] = useState(-1);
  const player = useRef<HTMLAudioElement>(null);
  const rows = useRef<(HTMLButtonElement | null)[]>([]);
  const name = titleOf(w.meetings.find((m) => m.meeting_id === id)?.meeting_name || id);
  const request = w.request;
  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    let blobUrl = "";
    async function read() {
      let latest: Task | undefined;
      if (audioLocation) {
        const response = await request("/api/process/tasks/" + encodeURIComponent(audioLocation.taskId), { signal });
        if (!response.ok) throw Error();
        latest = await response.json();
      } else {
        const params = new URLSearchParams({ meeting_id: id, status: "succeeded", limit: "1" });
        const page = await request("/api/process/tasks?" + params, { signal });
        if (!page.ok) throw Error();
        [latest] = (await page.json()).tasks;
      }
      if (!latest) {
        setMissing("这场会议未保留处理记录，仍可通过问答查询资料。");
        return;
      }
      const base = "/api/process/tasks/" + encodeURIComponent(latest.task_id);
      const response = await request(base + "/result", { signal });
      if (!response.ok) throw Error();
      const data: Result = await response.json();
      if (data.meeting_id !== id || !Array.isArray(data.segments)) throw Error();
      if (signal.aborted) return;
      setTask(latest);
      setResult(data);
      if (data.has_audio) {
        try {
          const media = await request(base + "/audio", { signal });
          if (!media.ok) throw Error();
          const body = await media.blob();
          if (!signal.aborted) {
            blobUrl = URL.createObjectURL(body);
            setUrl(blobUrl);
          }
        } catch {
          if (!signal.aborted) setMediaError(true);
        }
      }
    }
    read().catch(() => {
      if (!signal.aborted) setMissing("暂时无法读取会议详情，请稍后重新打开。");
    });
    return () => {
      controller.abort();
      if (blobUrl) URL.revokeObjectURL(blobUrl);
    };
  }, [id, request, audioLocation]);

  const segments = result?.segments || [];
  function showRow(index: number, alignTop = false) {
    const row = rows.current[index];
    const box = row?.parentElement;
    if (row && box) {
      const top = row.getBoundingClientRect().top - box.getBoundingClientRect().top;
      if (alignTop || top < 0 || top + row.offsetHeight > box.clientHeight) {
        box.scrollBy({ top: top - 12, behavior: "smooth" });
      }
    }
  }
  function jump(i: number, play = false) {
    setFilter("");
    setActive(i);
    const audio = player.current,
      time = segments[i]?.start;
    if (audio && time != null) {
      audio.currentTime = time;
      if (play)
        void audio.play().catch(() => {
          if (audio.error) setMediaError(true);
        });
    }
    requestAnimationFrame(() => showRow(i, !play));
  }
  function sync() {
    const audio = player.current;
    if (!audio) return;
    const t = audio.currentTime;
    const covers = (s: Segment) => s.start != null && s.end != null && s.start <= t && s.end > t;
    const overlap = segments.findIndex((s) => s.recovered_from_overlap && covers(s));
    const index = overlap >= 0 ? overlap : segments.findIndex(covers);
    if (index >= 0 && index !== active) {
      setActive(index);
      if (!filter && !audio.paused) showRow(index);
    }
  }
  function seekCitation() {
    if (!audioLocation || !player.current) return;
    const index = segments.findIndex((segment) => segment.start === audioLocation.start);
    if (index >= 0) jump(index);
  }
  function noteSources(indices: number[]) {
    return indices.map((n) => segments[n] && (
      <button className="cite" key={n} onClick={() => jump(n)} aria-label={"定位原文 " + (n + 1)}>
        {segments[n].start != null ? clock(segments[n].start!) : "第 " + (n + 1) + " 段"}
      </button>
    ));
  }
  const matches = (s: Segment) => s.text.toLowerCase().includes(filter.trim().toLowerCase());
  return (
    <div className="meeting-page">
      <section className="panel detail-head">
        <div>
          <h1>{name}</h1>
          <p>
            {task &&
              new Date(task.created_at * 1000).toLocaleString("zh-CN", {
                dateStyle: "medium",
                timeStyle: "short",
              })}
            {segments.length > 0 && " · " + segments.length + " 段原文"}
          </p>
        </div>
        <Button type="primary" icon={<MessageOutlined />} onClick={ask}>
          就这场会议提问
        </Button>
      </section>
      {missing ? (
        <Alert type="info" showIcon message={missing} />
      ) : !result ? (
        <div className="center">
          <Spin />
        </div>
      ) : (
        <div className="detail-grid">
          <section className="panel notes">
            <h2>
              <span className="badge ai">
                <Spark />
              </span>
              {result.summary_kind === "highlights" ? "会议摘录" : "会议纪要"}
            </h2>
            {result.minutes ? (
              <>
                {Object.entries(result.minutes).map(
                  ([name, items]) =>
                    items.length > 0 && (
                      <div key={name}>
                        <h3>{name === "决定" ? "会议决定" : name === "待办" ? "待办事项" : "核心要点"}</h3>
                        <ul>
                          {(name === "要点" && !showAllHighlights ? items.slice(0, 8) : items).map((item, i) => (
                            <li key={i}>
                              {readable(item.text)}{" "}
                              {noteSources(item.segments.slice(0, 4))}
                              {item.segments.length > 4 && (
                                <details className="note-sources">
                                  <summary>另有 {item.segments.length - 4} 处原文</summary>
                                  {noteSources(item.segments.slice(4))}
                                </details>
                              )}
                            </li>
                          ))}
                        </ul>
                        {name === "要点" && items.length > 8 && (
                          <Button type="link" onClick={() => setShowAllHighlights((show) => !show)}>
                            {showAllHighlights ? "收起其余要点" : `展开其余 ${items.length - 8} 条要点`}
                          </Button>
                        )}
                      </div>
                    ),
                )}
                <small>
                  {result.summary_kind === "highlights"
                    ? "云端纪要暂不可用，已在本机选取原文片段。"
                    : "由 AI 根据原文整理。"}
                  点击标记可核对出处。
                </small>
              </>
            ) : (
              <>
                <small>这场会议只保留了原文摘录。</small>
                <p className="excerpt">
                  {readable(result.summary || result.transcript).replace(/^会议纪要（本地提取）\s*/, "")}
                </p>
              </>
            )}
            {!!result.minutes_coverage?.incomplete.length && !notice && (
              <Alert type="info" showIcon message="已保留生成的纪要。部分录音仍待整理。" />
            )}
            <Popconfirm
              title={result.summary_kind === "ai" && !result.minutes_coverage?.incomplete.length ? "重新整理会议纪要？" : "生成 AI 会议纪要？"}
              description="会将这场会议的文字发送至已配置的 AI 服务。"
              onConfirm={() => createNotes(result.summary_kind === "ai" && !result.minutes_coverage?.incomplete.length)}
            >
              <Button loading={creating}>{result.summary_kind !== "ai" ? "生成 AI 纪要" : result.minutes_coverage?.incomplete.length ? "重试整理纪要" : "重新整理纪要"}</Button>
            </Popconfirm>
            {notice && <Alert type="info" message={notice} showIcon />}
          </section>
          <section className="panel transcript">
            <h2>
              <span className="badge folder">
                {result.has_audio ? <AudioOutlined /> : <FileTextOutlined />}
              </span>
              {result.has_audio ? "录音与逐字稿" : "会议原文"}
            </h2>
            {result.has_audio &&
              (mediaError ? (
                <Alert type="warning" message="录音暂时无法播放，仍可查看原文。" />
              ) : url ? (
                <audio
                  controls
                  preload="metadata"
                  ref={player}
                  src={url}
                  onLoadedMetadata={seekCitation}
                  onTimeUpdate={sync}
                  onError={() => setMediaError(true)}
                />
              ) : (
                <small>录音加载中…</small>
              ))}
            <Input
              prefix={<SearchOutlined />}
              aria-label="搜索原文"
              placeholder="搜索原文"
              allowClear
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
            <div className="passages">
              {segments.map(
                (s, i) =>
                  matches(s) && (
                    <button
                      className={i === active ? "playing" : ""}
                      key={i}
                      ref={(el) => {
                        rows.current[i] = el;
                      }}
                      onClick={() => jump(i, true)}
                    >
                      <span>
                        {s.start != null ? (
                          <>
                            <b>{s.recovered_from_overlap ? "多人同时发言" : voice(s.speaker_id)}</b> {url && <PlayCircleOutlined />}
                            {clock(s.start)}
                          </>
                        ) : (
                          "第 " + (i + 1) + " 段"
                        )}
                      </span>
                      {readable(s.text)}
                    </button>
                  ),
              )}
              {!segments.some(matches) && <p>没有匹配的原文</p>}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
