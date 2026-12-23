import { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Button, Dropdown, Input, Spin, Popconfirm, Select, message } from "antd";
import {
  AudioOutlined,
  CheckSquareOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  FileTextOutlined,
  FolderOutlined,
  MessageOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  SearchOutlined,
  StarFilled,
  StarOutlined,
} from "@ant-design/icons";
import { Spark } from "./Artwork";
import { clock, readable, titleOf, transcriptLines, voice } from "./display";
import type { AudioLocation, Workspace } from "./useWorkspace";

type Segment = { text: string; start?: number; end?: number; line_start?: number; line_end?: number; speaker_id?: string; recovered_from_overlap?: boolean; recovered_from_context?: boolean };
type Note = { text: string; segments: number[]; manual?: boolean };
type Result = {
  meeting_id: string;
  segments: Segment[];
  transcript: string;
  summary: string;
  summary_kind?: string;
  minutes?: Record<string, Note[]>;
  minutes_coverage?: { incomplete: number[][]; edited?: boolean };
  has_audio: boolean;
};
type Task = { task_id: string; created_at: number };

export function MeetingDetail({ w, id, ask, audioLocation, onRename, onDelete }: {
  w: Workspace;
  id: string;
  ask: (taskId?: string) => void;
  audioLocation?: AudioLocation;
  onRename?: (id: string, currentName: string) => void;
  onDelete?: (id: string) => void;
}) {
  const [result, setResult] = useState<Result>();
  const [task, setTask] = useState<Task>();
  const [versions, setVersions] = useState<Task[]>([]);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [missing, setMissing] = useState("");
  const [url, setUrl] = useState("");
  const [mediaError, setMediaError] = useState(false);
  const [filter, setFilter] = useState("");
  const [creating, setCreating] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [editingMinutes, setEditingMinutes] = useState(false);
  const [draftMinutes, setDraftMinutes] = useState<Record<string, Note[]>>({});
  const [savingMinutes, setSavingMinutes] = useState(false);
  const [notice, setNotice] = useState("");
  const [showAllHighlights, setShowAllHighlights] = useState(false);
  const [section, setSection] = useState("");
  const transcript = useRef<HTMLElement>(null);
  const notesPanel = useRef<HTMLElement>(null);
  const pendingJump = useRef<{ index: number; play: boolean } | null>(null);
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
      setSection("");
      setShowAllHighlights(false);
      notesPanel.current?.scrollIntoView({ block: "start" });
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
  const currentMeeting =
    w.allMeetings.find((m) => m.meeting_id === id) || w.meetings.find((m) => m.meeting_id === id);
  const name = titleOf(currentMeeting?.meeting_name || id);
  const request = w.request;

  function beginEditMinutes() {
    const base = result?.minutes || {};
    setDraftMinutes({
      要点: (base["要点"] || []).map((row) => ({ ...row, segments: [...(row.segments || [])] })),
      决定: (base["决定"] || []).map((row) => ({ ...row, segments: [...(row.segments || [])] })),
      待办: (base["待办"] || []).map((row) => ({ ...row, segments: [...(row.segments || [])] })),
    });
    setEditingMinutes(true);
  }

  async function saveEditedMinutes() {
    if (!task || savingMinutes) return;
    setSavingMinutes(true);
    setNotice("");
    try {
      const r = await request("/api/process/tasks/" + encodeURIComponent(task.task_id) + "/minutes", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ minutes: draftMinutes }),
      });
      if (!r.ok) throw Error();
      const updated = await r.json();
      setResult((old) => (old ? { ...old, ...updated } : old));
      setEditingMinutes(false);
      void message.success("纪要修改已保存");
    } catch {
      void message.error("保存纪要失败，请重试");
    } finally {
      setSavingMinutes(false);
    }
  }

  async function exportFile(format: "docx" | "pdf", includeTranscript: boolean) {
    if (!task || exporting) return;
    setExporting(true);
    try {
      const params = new URLSearchParams({ format, include_transcript: includeTranscript ? "true" : "false" });
      const res = await request(`/api/process/tasks/${encodeURIComponent(task.task_id)}/export?${params}`);
      if (!res.ok) throw Error(res.status === 503 ? "当前环境未检测到 PDF 导出浏览器" : "导出失败");
      const blob = await res.blob();
      const href = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = href;
      a.download = `${name}.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
      void message.success(`已导出 ${format.toUpperCase()} 文件`);
    } catch (e) {
      void message.error(e instanceof Error ? e.message : "导出失败");
    } finally {
      setExporting(false);
    }
  }

  async function importTodos() {
    if (!task || importing) return;
    setImporting(true);
    try {
      const res = await w.importActionsFromTask(task.task_id);
      void message.success(res.added ? `已导入 ${res.added} 条待办（跳过 ${res.skipped} 条重复）` : "没有新增待办可导入");
    } catch {
      void message.error("导入待办失败，请重试");
    } finally {
      setImporting(false);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    async function read() {
      setMissing("");
      setMediaError(false);
      setEditingMinutes(false);
      setTask(undefined);
      setResult(undefined);
      let list: Task[] = [];
      try {
        const params = new URLSearchParams({ meeting_id: id, status: "succeeded", limit: "20" });
        const page = await request("/api/process/tasks?" + params, { signal });
        if (page.ok) list = (await page.json()).tasks || [];
      } catch {
        // Non-fatal; fallback below.
      }
      if (!signal.aborted) setVersions(list);
      let latest: Task | undefined;
      if (selectedTaskId !== null) {
        latest = selectedTaskId
          ? list.find((item) => item.task_id === selectedTaskId)
          : list[0];
        if (!latest && selectedTaskId) {
          const response = await request("/api/process/tasks/" + encodeURIComponent(selectedTaskId), { signal });
          if (response.ok) latest = await response.json();
        }
      } else if (audioLocation) {
        const response = await request("/api/process/tasks/" + encodeURIComponent(audioLocation.taskId), { signal });
        if (!response.ok) throw Error();
        latest = await response.json();
      } else {
        latest = list[0];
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
      setUrl("");
      if (data.has_audio) {
        try {
          // The authenticated session endpoint sets a path-scoped HttpOnly
          // cookie so the browser can stream and seek with native Range
          // requests without fetching the entire recording into memory.
          const media = await request(base + "/audio/session", { method: "POST", signal });
          if (!media.ok) throw Error();
          if (!signal.aborted) {
            setUrl(base + "/audio");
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
    };
  }, [id, request, audioLocation, selectedTaskId]);

  const segments = result?.segments || [];
  const lines = useMemo(() => transcriptLines((result?.segments || []).map((row) => row.text))
    .filter((line) => line.text.trim()), [result?.segments]);
  const lineLabels = useMemo(() => {
    const labels = new Map<number, string>();
    lines.forEach((line, i) => labels.set(line.index, line.time || "第 " + (i + 1) + " 段"));
    return labels;
  }, [lines]);
  const sections = Object.entries(result?.minutes || {}).filter(([, items]) => items.length);
  const sectionTitle = (name: string) => name === "决定" ? "会议决定" : name === "待办" ? "待办事项" : "核心要点";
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
    if (!play) setFilter("");
    setActive(i);
    const audio = player.current,
      time = segments[i]?.start;
    pendingJump.current = time != null && (!audio || audio.readyState < 1) ? { index: i, play } : null;
    if (audio && audio.readyState >= 1 && time != null) {
      audio.currentTime = time;
      if (play)
        void audio.play().catch(() => {
          if (audio.error) setMediaError(true);
        });
    }
    requestAnimationFrame(() => {
      showRow(i, !play);
      if (!play) {
        transcript.current?.scrollIntoView({ block: "nearest" });
        rows.current[i]?.focus({ preventScroll: true });
      }
    });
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
    if (pendingJump.current != null) {
      jump(pendingJump.current.index, pendingJump.current.play);
      return;
    }
    if (!audioLocation || !player.current || audioLocation.start == null) return;
    const index = segments.findIndex((segment) => segment.start === audioLocation.start);
    if (index >= 0) jump(index);
  }
  useEffect(() => {
    if (!audioLocation || task?.task_id !== audioLocation.taskId) return;
    const index = audioLocation.segmentIndex ?? (audioLocation.line != null
      ? segments.findIndex((segment) => segment.line_start === audioLocation.line) : -1);
    if (index >= 0) jump(index);
  }, [result, audioLocation, task?.task_id]);
  function noteSources(indices: number[]) {
    const targets = indices.map((n) => lineLabels.has(n) ? n : lines.find((line) => line.index >= n)?.index);
    return [...new Set(targets)].map((n) => n != null && (
      <button className="cite" key={n} onClick={() => jump(n)} aria-label={"定位原文 " + (n + 1)}>
        {segments[n].start != null ? clock(segments[n].start!) : lineLabels.get(n)}
      </button>
    ));
  }
  const query = filter.trim().toLowerCase();
  const matches = query ? lines.filter((s) => s.text.toLowerCase().includes(query)) : lines;
  function highlight(value: string) {
    const start = query ? value.toLowerCase().indexOf(query) : -1;
    if (start < 0) return value;
    return <>{value.slice(0, start)}<mark>{value.slice(start, start + query.length)}</mark>{value.slice(start + query.length)}</>;
  }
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
            {lines.length > 0 && " · " + lines.length + " 段原文"}
          </p>
        </div>
        <div className="detail-actions">
          {!w.scoped && (
            <Button
              icon={currentMeeting?.starred ? <StarFilled style={{ color: "#e6a23c" }} /> : <StarOutlined />}
              onClick={() => void w.updateMeetingMeta(id, { starred: !currentMeeting?.starred })}
            >
              {currentMeeting?.starred ? "已收藏" : "收藏"}
            </Button>
          )}
          {!w.scoped && (
            <Button
              icon={<FolderOutlined />}
              onClick={() => void w.updateMeetingMeta(id, { archived: !currentMeeting?.archived })}
            >
              {currentMeeting?.archived ? "取消归档" : "归档"}
            </Button>
          )}
          {versions.length > 1 && (
            <Select
              aria-label="切换历史版本"
              className="version-select"
              value={task?.task_id || versions[0]?.task_id}
              onChange={(val) => setSelectedTaskId(val === versions[0]?.task_id ? "" : val)}
              options={versions.map((v, idx) => ({
                value: v.task_id,
                label: `第 ${versions.length - idx} 版${idx === 0 ? "（最新）" : ""} · ${new Date(v.created_at * 1000).toLocaleDateString("zh-CN")}`,
              }))}
            />
          )}
          {task && (
            <Dropdown
              menu={{
                items: [
                  { key: "docx", label: "导出 Word（纪要）", onClick: () => void exportFile("docx", false) },
                  { key: "docx-full", label: "导出 Word（含原文）", onClick: () => void exportFile("docx", true) },
                  { key: "pdf", label: "导出 PDF（纪要）", onClick: () => void exportFile("pdf", false) },
                  { key: "pdf-full", label: "导出 PDF（含原文）", onClick: () => void exportFile("pdf", true) },
                ],
              }}
            >
              <Button icon={<DownloadOutlined />} loading={exporting}>
                导出
              </Button>
            </Dropdown>
          )}
          {onRename && !w.scoped && (
            <Button
              icon={<EditOutlined />}
              onClick={() => onRename(id, currentMeeting?.meeting_name || id)}
            >
              重命名
            </Button>
          )}
          {onDelete && !w.scoped && (
            <Popconfirm
              title="确定删除这场会议吗？"
              description="将移除会议索引、关联待办和问答记录。"
              okText="删除"
              cancelText="取消"
              okButtonProps={{ danger: true }}
              onConfirm={() => onDelete(id)}
            >
              <Button danger icon={<DeleteOutlined />}>
                删除
              </Button>
            </Popconfirm>
          )}
          <Button type="primary" icon={<MessageOutlined />} disabled={!task || !result} onClick={() => ask(task?.task_id)}>
            就这场会议提问
          </Button>
        </div>
      </section>
      {versions.length > 1 && task && task.task_id !== versions[0]?.task_id && (
        <Alert
          type="warning"
          showIcon
          message="当前正在查看历史版本"
          action={
            <Button size="small" onClick={() => setSelectedTaskId("")}>
              回到最新版
            </Button>
          }
        />
      )}
      {missing ? (
        <Alert type="info" showIcon message={missing} />
      ) : !result ? (
        <div className="center">
          <Spin />
        </div>
      ) : (
        <div className="detail-grid">
          <section className="panel notes" ref={notesPanel}>
            <div className="panel-head">
              <h2>
                <span className="badge ai">
                  <Spark />
                </span>
                {result.summary_kind === "highlights" ? "会议摘录" : "会议纪要"}
              </h2>
              <div className="head-tools">
                {!w.scoped && task && result.minutes && !editingMinutes && (
                  <button className="link" onClick={beginEditMinutes}>
                    <EditOutlined /> 编辑纪要
                  </button>
                )}
                {!w.scoped && task && (result.minutes?.["待办"]?.length || 0) > 0 && !editingMinutes && (
                  <button className="link" disabled={importing} onClick={() => void importTodos()}>
                    <CheckSquareOutlined /> 导入待办中心
                  </button>
                )}
                <button className="link mobile-jump" onClick={() => transcript.current?.scrollIntoView()}>
                  {result.has_audio ? "听录音 · 查原文" : "查原文"}
                </button>
              </div>
            </div>
            {editingMinutes ? (
              <div className="minutes-editor">
                {(["要点", "决定", "待办"] as const).map((key) => (
                  <div key={key} className="editor-section">
                    <div className="editor-section-head">
                      <h3>{sectionTitle(key)}</h3>
                      <Button
                        size="small"
                        icon={<PlusOutlined />}
                        onClick={() =>
                          setDraftMinutes((old) => ({
                            ...old,
                            [key]: [...(old[key] || []), { text: "", segments: [] }],
                          }))
                        }
                      >
                        添加
                      </Button>
                    </div>
                    {(draftMinutes[key] || []).map((row, idx) => (
                      <div key={idx} className="editor-row">
                        <Input.TextArea
                          autoSize={{ minRows: 1, maxRows: 4 }}
                          maxLength={1000}
                          value={row.text}
                          onChange={(e) =>
                            setDraftMinutes((old) => ({
                              ...old,
                              [key]: (old[key] || []).map((item, i) =>
                                i === idx ? { ...item, text: e.target.value } : item,
                              ),
                            }))
                          }
                        />
                        <button
                          className="icon-act danger"
                          aria-label="删除条目"
                          onClick={() =>
                            setDraftMinutes((old) => ({
                              ...old,
                              [key]: (old[key] || []).filter((_, i) => i !== idx),
                            }))
                          }
                        >
                          <DeleteOutlined />
                        </button>
                      </div>
                    ))}
                  </div>
                ))}
                <div className="editor-footer">
                  <Button onClick={() => setEditingMinutes(false)} disabled={savingMinutes}>
                    取消
                  </Button>
                  <Button type="primary" loading={savingMinutes} onClick={() => void saveEditedMinutes()}>
                    保存修改
                  </Button>
                </div>
              </div>
            ) : result.minutes ? (
              <>
                {sections.length > 1 && (
                  <div className="note-filter" role="group" aria-label="筛选纪要">
                    <button aria-pressed={!section} onClick={() => setSection("")}>全部</button>
                    {sections.map(([name, items]) => (
                      <button key={name} aria-pressed={section === name} onClick={() => setSection(name)}>
                        {name} <span>{items.length}</span>
                      </button>
                    ))}
                  </div>
                )}
                {sections.map(
                  ([name, items]) =>
                    (!section || section === name) && (
                      <div key={name}>
                        <h3>{sectionTitle(name)}</h3>
                        <ul>
                          {(name === "要点" && !showAllHighlights ? items.slice(0, 8) : items).map((item, i) => (
                            <li key={i}>
                              {readable(item.text)}{" "}
                              {item.manual && <span className="muted">（人工补充，未核验原文）</span>}
                              {!item.manual && noteSources(item.segments.slice(0, 4))}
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
            {result.minutes_coverage?.edited && (
              <Alert type="info" showIcon message="此纪要包含人工编辑。AI 问答依据原始会议记录，人工补充会标明未核验。" />
            )}
            <Popconfirm
              title={result.summary_kind === "ai" && !result.minutes_coverage?.incomplete.length ? "重新整理会议纪要？" : "生成 AI 会议纪要？"}
              description={result.minutes_coverage?.edited ? "重新整理会替换当前人工编辑内容，并调用 AI 服务。" : "会将这场会议的文字发送至已配置的 AI 服务。"}
              onConfirm={() => createNotes(result.summary_kind === "ai" && !result.minutes_coverage?.incomplete.length)}
            >
              <Button loading={creating}>{result.summary_kind !== "ai" ? "生成 AI 纪要" : result.minutes_coverage?.incomplete.length ? "重试整理纪要" : "重新整理纪要"}</Button>
            </Popconfirm>
            {notice && <Alert type="info" message={notice} showIcon />}
          </section>
          <section className="panel transcript" ref={transcript}>
            <div className="panel-head">
              <h2>
                <span className="badge folder">
                  {result.has_audio ? <AudioOutlined /> : <FileTextOutlined />}
                </span>
                {result.has_audio ? "录音与逐字稿" : "会议原文"}
              </h2>
              <button className="link mobile-jump" onClick={() => notesPanel.current?.scrollIntoView()}>返回纪要</button>
            </div>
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
              suffix={query ? <span className="match-count" role="status">{matches.length} 段</span> : null}
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
            <div className="passages">
              {matches.map(({ index: i, text }) => {
                const s = segments[i];
                return (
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
                            <b>{s.recovered_from_context ? "录音复核补充" : s.recovered_from_overlap ? "多人同时发言" : voice(s.speaker_id)}</b> {url && <PlayCircleOutlined />}
                            {clock(s.start)}
                          </>
                        ) : (
                          lineLabels.get(i)
                        )}
                      </span>
                      {highlight(text)}
                    </button>
                  );
              })}
              {!matches.length && <p>没有匹配的原文</p>}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
