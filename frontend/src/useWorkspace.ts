import { useCallback, useEffect, useRef, useState } from "react";
import {
  clearSessionBackup,
  listAllBackupChunks,
  markChunkUploaded,
  saveBackupChunk,
  type BackupChunk,
} from "./recordingBackup";

type ProgressEvent = {
  stage: string;
  progress: number;
  status: string;
  index_status: string | null;
  done: boolean;
};
type Source = {
  chunk_id: string;
  meeting_id: string;
  content: string;
  meeting_name: string;
  speaker_id: string | null;
  start_time: number | null;
  end_time: number | null;
  audio_task_id?: string;
  task_id?: string;
  line_start?: number;
  line_end?: number;
};
export type AudioLocation = { taskId: string; start?: number; line?: number; segmentIndex?: number };
export type Answer = {
  status: string;
  answer: string;
  sources: Source[];
  message?: string;
  evidence_reason?: string | null;
  effective_question?: string;
  turn_id?: string;
  created_at?: number;
};
export type Turn = {
  turn_id: string;
  meeting_id: string;
  meeting_ids?: string[] | null;
  task_id?: string | null;
  question: string;
  status: string;
  answer: string;
  sources: Source[];
  evidence_reason?: string | null;
  effective_question?: string;
  created_at: number;
  message?: string;
};
export type RecentTask = {
  task_id: string;
  meeting_id: string;
  status: string;
  stage: string;
  progress: number;
  index_status: string | null;
  error?: string | null;
  created_at: number;
  updated_at: number;
};
export type Meeting = {
  meeting_id: string;
  meeting_name: string;
  status?: string;
  updated_at?: string;
  archived?: boolean;
  starred?: boolean;
  tags?: string[];
};
export type ActionItem = {
  item_id: string;
  meeting_id: string;
  title: string;
  owner: string;
  due_date: string;
  status: string;
  source_segments: number[];
  source_task_id?: string | null;
  group_id?: string;
  created_at: number;
  updated_at: number;
};
export type ActionCounts = { total: number; pending: number; in_progress: number; done: number; overdue: number };
export type ActionSummary = {
  totals: ActionCounts;
  owners: (ActionCounts & { owner: string })[];
  meetings: (ActionCounts & { meeting_id: string })[];
  linked_groups: (ActionCounts & { group_id: string; title: string; meeting_ids: string[] })[];
};
export type ActionProgress = {
  items: ActionItem[];
  counts?: { total: number; pending: number; in_progress: number; done: number };
  events: { event_id: string; item_id: string; status: string; note: string; change_kind: string; created_at: number;
    details?: { actor: string; before: ActionEventValues | null; after: ActionEventValues | null } | null }[];
};
type ActionEventValues = Pick<ActionItem, "title" | "owner" | "due_date" | "status" | "group_id">;

const SESSION_KEY = "ca.session.v1";

type SavedSession = {
  token: string;
  access: "account" | "token";
  authName: string;
  scoped: boolean;
};

function readSavedSession(): SavedSession | null {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (
      data &&
      typeof data.token === "string" &&
      data.token.trim() &&
      (data.access === "account" || data.access === "token") &&
      typeof data.authName === "string"
    ) {
      return { token: data.token, access: data.access, authName: data.authName, scoped: Boolean(data.scoped) };
    }
  } catch {
    // Ignore storage access errors in restricted browsers.
  }
  return null;
}

function writeSavedSession(session: SavedSession | null) {
  try {
    if (session) localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    else localStorage.removeItem(SESSION_KEY);
  } catch {
    // Ignore storage quota or privacy-mode errors.
  }
}

async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const messages: Record<number, string> = {
      401: "用户名或密码不正确，请重试",
      403: "当前账号无权执行此操作",
      404: "找不到这场会议或资料",
      413: "文件过大，请拆分后上传",
      422: "请检查会议名称、问题长度或文件格式",
      429: "操作过于频繁，请稍后重试",
    };
    throw Error(messages[response.status] || "服务暂时无法响应，请稍后重试");
  }
  return response.json();
}

function friendly(error: unknown) {
  if (error instanceof Error && error.name === "NotAllowedError") return "请在浏览器中允许使用麦克风";
  if (error instanceof Error && error.name === "NotFoundError") return "未找到麦克风，请连接设备或改用上传资料";
  if (error instanceof Error && error.name === "NotReadableError") return "无法使用麦克风，请检查设备是否被其他应用占用";
  if (error instanceof Error && /^[\u4e00-\u9fff]/.test(error.message)) return error.message;
  return "连接未完成，请检查网络或稍后重试";
}

async function streamProgress(
  response: Response,
  report: (event: ProgressEvent) => void,
  onAuthExpired: () => void,
) {
  if (!response.ok) await readJson(response);
  if (!response.body) throw Error("浏览器未收到进度流");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw Error("进度连接提前结束，可重连当前任务");
      buffer += value;
      let boundary: number;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const lines = buffer.slice(0, boundary).split("\n");
        const data = lines.find((line) => line.startsWith("data: "));
        buffer = buffer.slice(boundary + 2);
        if (lines.includes("event: auth-expired")) {
          onAuthExpired();
          throw Error("访问权限已失效，请重新登录后重连进度");
        }
        if (data) {
          const event: ProgressEvent = JSON.parse(data.slice(6));
          report(event);
          if (event.done) return event;
        }
      }
    }
  } finally {
    await reader.cancel();
  }
}

export function useWorkspace() {
  const [authOpen, setAuthOpen] = useState(false);
  const [access, setAccess] = useState<"account" | "token" | "anonymous" | null>(null);
  const [scoped, setScoped] = useState(false);
  const [authError, setAuthError] = useState("");
  const [signing, setSigning] = useState(false);
  const [answerQuestion, setAnswerQuestion] = useState("");
  const [taskError, setTaskError] = useState("");
  const [askedMeeting, setAskedMeeting] = useState("");
  const [authName, setAuthName] = useState("");
  const [draftToken, setDraftToken] = useState("");
  const [token, setToken] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");

  const [meeting, setMeetingValue] = useState("");
  const [qaTaskId, setQaTaskId] = useState("");
  const [qaMeetingIds, setQaMeetingIdsValue] = useState<string[]>([]);
  function setMeeting(id: string, taskId = "") {
    if (id === meeting && taskId === qaTaskId && !qaMeetingIds.length) return;
    askRequest.current?.abort();
    historyRequest.current?.abort();
    setAsking(false);
    setMeetingValue(id);
    setQaTaskId(taskId);
    setQaMeetingIdsValue([]);
    setTurns([]);
    setAnswer(undefined);
    setAnswerQuestion("");
  }
  function setQaMeetingIds(ids: string[]) {
    const selection = [...new Set(ids)].sort();
    if (!meeting && !qaTaskId && selection.join("\0") === qaMeetingIds.join("\0")) return;
    askRequest.current?.abort();
    historyRequest.current?.abort();
    setAsking(false);
    setMeetingValue("");
    setQaTaskId("");
    setQaMeetingIdsValue(selection);
    setTurns([]);
    setAnswer(undefined);
    setAnswerQuestion("");
  }
  const [uploadMeeting, setUploadMeeting] = useState("");
  const [uploadHotwords, setUploadHotwords] = useState("");
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [allMeetings, setAllMeetings] = useState<Meeting[]>([]);
  const [qaSearch, setQaSearch] = useState("");
  const [qaMeetings, setQaMeetings] = useState<Meeting[]>([]);
  const [qaNextCursor, setQaNextCursor] = useState<string | null>(null);
  const [loadingQaMeetings, setLoadingQaMeetings] = useState(false);
  const qaMeetingRequest = useRef<AbortController | null>(null);
  const [librarySearch, setLibrarySearch] = useState("");
  const [archivedFilter, setArchivedFilter] = useState<"active" | "archived" | "all">("active");
  const [starredOnly, setStarredOnly] = useState(false);
  const [tagFilter, setTagFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [allTags, setAllTags] = useState<string[]>([]);
  const [actions, setActions] = useState<ActionItem[]>([]);
  const [actionSummary, setActionSummary] = useState<ActionSummary>();
  const [loadingActions, setLoadingActions] = useState(false);
  const [nextMeetingCursor, setNextMeetingCursor] = useState<string | null>(null);
  const [loadingMeetings, setLoadingMeetings] = useState(false);
  const meetingRequest = useRef<AbortController | null>(null);
  const [recentTasks, setRecentTasks] = useState<RecentTask[]>([]);
  const [loadingTasks, setLoadingTasks] = useState(false);
  const recoveredOnce = useRef(false);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const historyRequest = useRef<AbortController | null>(null);
  const [file, setFile] = useState<File>();
  const [question, setQuestion] = useState("");
  const [progress, setProgress] = useState<ProgressEvent>();
  const [taskId, setTaskId] = useState("");
  const [completedUpload, setCompletedUpload] = useState<{ name: string; taskId: string }>();
  const [answer, setAnswer] = useState<Answer>();
  const [processing, setProcessing] = useState(false);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState("");
  const stream = useRef<AbortController | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const [recording, setRecording] = useState(false);
  const [recordingPaused, setRecordingPaused] = useState(false);
  const [recordingElapsed, setRecordingElapsed] = useState(0);
  const [recordingSince, setRecordingSince] = useState(0);
  const [micLevel, setMicLevel] = useState(0);
  const [backupChunks, setBackupChunks] = useState<BackupChunk[]>([]);
  const [syncingBackup, setSyncingBackup] = useState(false);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const meterFrame = useRef<number | null>(null);
  const pausedAccum = useRef(0);
  const askRequest = useRef<AbortController | null>(null);
  const answerScope = useRef("");
  useEffect(() => {
    if (!recording) return;
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [recording]);
  useEffect(
    () => () => {
      askRequest.current?.abort();
      historyRequest.current?.abort();
      stream.current?.abort();
      meetingRequest.current?.abort();
      qaMeetingRequest.current?.abort();
      recorder.current?.stream.getTracks().forEach((track) => track.stop());
    },
    [],
  );

  const request = useCallback(
    async (path: string, init: RequestInit = {}) => {
      const headers = new Headers(init.headers);
      if (token.trim()) headers.set("Authorization", `Bearer ${token.trim()}`);
      const response = await fetch(path, { ...init, headers });
      if (response.status === 401 && path !== "/api/auth/logout") {
        clearSession();
        setAuthError("请重新登录后继续");
        setAuthOpen(true);
        throw Error("登录状态已失效，请重新登录");
      }
      return response;
    },
    [token],
  );

  async function loadMeetings(cursor?: string, search = librarySearch) {
    meetingRequest.current?.abort();
    const controller = new AbortController();
    meetingRequest.current = controller;
    const params = new URLSearchParams({ limit: "50" });
    if (cursor) params.set("cursor", cursor);
    if (search.trim()) params.set("q", search.trim());
    if (archivedFilter === "active") params.set("archived", "false");
    else if (archivedFilter === "archived") params.set("archived", "true");
    if (starredOnly) params.set("starred", "true");
    if (tagFilter.trim()) params.set("tag", tagFilter.trim());
    if (dateFrom) params.set("date_from", dateFrom);
    if (dateTo) params.set("date_to", dateTo);
    setLoadingMeetings(true);
    try {
      const result = await readJson<{ meetings: Meeting[]; next_cursor: string | null }>(
        await request(`/api/agent/meetings/page?${params}`, { signal: controller.signal }),
      );
      if (controller.signal.aborted) return;
      setMeetings((previous) => {
        if (!cursor) return result.meetings;
        const known = new Set(previous.map((item) => item.meeting_id));
        return [...previous, ...result.meetings.filter((item) => !known.has(item.meeting_id))];
      });
      setNextMeetingCursor(result.next_cursor);
    } catch (error) {
      if (!controller.signal.aborted) throw error;
    } finally {
      if (meetingRequest.current === controller) setLoadingMeetings(false);
    }
  }

  async function loadAllMeetings() {
    if (!access || scoped) return;
    try {
      const collected: Meeting[] = [];
      let cur: string | null = null;
      for (let i = 0; i < 5; i++) {
        const params = new URLSearchParams({ limit: "100" });
        if (cur) params.set("cursor", cur);
        const page = await readJson<{ meetings: Meeting[]; next_cursor: string | null }>(
          await request(`/api/agent/meetings/page?${params}`),
        );
        collected.push(...page.meetings);
        cur = page.next_cursor;
        if (!cur) break;
      }
      setAllMeetings(previous => [...new Map([...previous, ...collected].map(item => [item.meeting_id, item])).values()]);
    } catch {
      // Non-blocking; filtered library list remains available.
    }
  }

  async function loadQaMeetings(cursor?: string) {
    if (!access || scoped) return;
    qaMeetingRequest.current?.abort();
    const controller = new AbortController();
    qaMeetingRequest.current = controller;
    const params = new URLSearchParams({ limit: "50" });
    if (cursor) params.set("cursor", cursor);
    if (qaSearch.trim()) params.set("q", qaSearch.trim());
    setLoadingQaMeetings(true);
    try {
      const page = await readJson<{ meetings: Meeting[]; next_cursor: string | null }>(
        await request(`/api/agent/meetings/page?${params}`, { signal: controller.signal }),
      );
      if (controller.signal.aborted) return;
      setQaMeetings(previous => [...new Map([...(cursor ? previous : []), ...page.meetings]
        .map(item => [item.meeting_id, item])).values()]);
      setAllMeetings(previous => [...new Map([...previous, ...page.meetings]
        .map(item => [item.meeting_id, item])).values()]);
      setQaNextCursor(page.next_cursor);
    } catch (e) {
      if (!controller.signal.aborted) setError(friendly(e));
    } finally {
      if (qaMeetingRequest.current === controller) setLoadingQaMeetings(false);
    }
  }

  useEffect(() => {
    if (!access || scoped) return;
    setQaNextCursor(null);
    setQaMeetings([]);
    const timer = window.setTimeout(() => void loadQaMeetings(), qaSearch ? 220 : 0);
    return () => {
      window.clearTimeout(timer);
      qaMeetingRequest.current?.abort();
    };
  }, [access, token, scoped, qaSearch]);

  async function loadTags() {
    if (!access || scoped) return;
    try {
      const result = await readJson<{ tags: string[] }>(await request("/api/agent/meetings/tags"));
      setAllTags(result.tags || []);
    } catch {
      // Non-blocking.
    }
  }

  async function loadActions() {
    if (!access || scoped) return;
    setLoadingActions(true);
    try {
      const now = new Date();
      const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
      const [result, summary] = await Promise.all([
        request("/api/actions?limit=500").then(readJson<{ items: ActionItem[] }>),
        request(`/api/actions/summary?today=${today}`).then(readJson<ActionSummary>),
      ]);
      setActions(result.items || []);
      setActionSummary(summary);
    } catch {
      // Non-blocking.
    } finally {
      setLoadingActions(false);
    }
  }

  async function refreshBackupState() {
    const items = await listAllBackupChunks();
    setBackupChunks(items.filter((item) => !item.uploaded));
  }

  async function loadRecentTasks(autoRecover = false) {
    if (!access || scoped) return;
    setLoadingTasks(true);
    try {
      const result = await readJson<{ tasks: RecentTask[] }>(
        await request("/api/process/tasks?limit=12"),
      );
      setRecentTasks(result.tasks);
      if (autoRecover && !recoveredOnce.current) {
        recoveredOnce.current = true;
        const active = result.tasks.find(
          (item) =>
            item.status === "queued" ||
            item.status === "running" ||
            (item.status === "succeeded" &&
              (item.index_status === "queued" || item.index_status === "running" || item.index_status === "pending")),
        );
        if (active && !taskId && !processing) {
          setUploadMeeting(active.meeting_id);
          setTaskId(active.task_id);
          setProgress({
            stage: active.stage,
            progress: active.progress,
            status: active.status,
            index_status: active.index_status,
            done: false,
          });
          setProcessing(true);
          void follow(active.task_id, active.meeting_id)
            .catch((e) => setTaskError(friendly(e)))
            .finally(() => setProcessing(false));
        }
      }
    } catch {
      // Non-blocking: task history may be forbidden for read-only accounts.
    } finally {
      setLoadingTasks(false);
    }
  }

  async function loadHistory(scope: string, taskId: string, meetingIds: string[]) {
    if (!access) return;
    historyRequest.current?.abort();
    const controller = new AbortController();
    historyRequest.current = controller;
    setLoadingHistory(true);
    try {
      const params = new URLSearchParams({ limit: "50" });
      params.set("task_id", taskId);
      if (scope.trim()) params.set("meeting_id", scope.trim());
      meetingIds.forEach((id) => params.append("meeting_ids", id));
      const result = await readJson<{ turns: Turn[] }>(
        await request(`/api/agent/history?${params}`, { signal: controller.signal }),
      );
      if (controller.signal.aborted) return;
      const matching = result.turns.filter((turn) => (turn.task_id || "") === taskId);
      setTurns(matching);
      const last = matching[matching.length - 1];
      if (last) {
        setAnswer({
          status: last.status,
          answer: last.answer,
          sources: last.sources,
          evidence_reason: last.evidence_reason,
          effective_question: last.effective_question,
          turn_id: last.turn_id,
          created_at: last.created_at,
        });
        setAnswerQuestion(last.question);
        setAskedMeeting(scope.trim());
      } else {
        setAnswer(undefined);
        setAnswerQuestion("");
      }
    } catch (e) {
      if (!controller.signal.aborted) setTurns([]);
    } finally {
      if (historyRequest.current === controller) setLoadingHistory(false);
    }
  }

  // Restore saved session if still valid, otherwise detect anonymous public mode.
  useEffect(() => {
    const controller = new AbortController();
    const saved = readSavedSession();
    async function bootstrap() {
      if (saved) {
        try {
          if (saved.access === "account") {
            const r = await fetch("/api/auth/me", {
              headers: { Authorization: `Bearer ${saved.token}` },
              signal: controller.signal,
            });
            if (r.ok && !controller.signal.aborted) {
              const me = await r.json();
              setToken(saved.token);
              setAccess("account");
              setAuthName(me.username || saved.authName);
              setScoped(Boolean(me.scoped));
              return;
            }
          } else {
            const check = await fetch("/api/agent/mode", {
              headers: { Authorization: `Bearer ${saved.token}` },
              signal: controller.signal,
            });
            if ((check.ok || check.status === 403) && !controller.signal.aborted) {
              setToken(saved.token);
              setAccess("token");
              setAuthName(saved.authName);
              setScoped(check.status === 403);
              return;
            }
          }
          writeSavedSession(null);
        } catch {
          // Network issue; keep saved session untouched until user retries.
        }
      }
      try {
        const r = await fetch("/api/agent/mode", { signal: controller.signal });
        if (r.ok && !controller.signal.aborted) setAccess((current) => current ?? "anonymous");
      } catch {
        // Offline or auth required.
      }
    }
    void bootstrap();
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!access || scoped) return;
    const timer = window.setTimeout(() => {
      void loadMeetings(undefined, librarySearch).catch((e) => setError(friendly(e)));
    }, librarySearch ? 220 : 0);
    return () => {
      window.clearTimeout(timer);
      meetingRequest.current?.abort();
    };
  }, [access, token, scoped, librarySearch, archivedFilter, starredOnly, tagFilter, dateFrom, dateTo]);

  useEffect(() => {
    if (access && !scoped) {
      void loadAllMeetings();
      void loadRecentTasks(true);
      void loadTags();
      void refreshBackupState();
    }
  }, [access, token, scoped]);

  useEffect(() => {
    if (access) void loadHistory(meeting, qaTaskId, qaMeetingIds);
    return () => historyRequest.current?.abort();
  }, [access, token, meeting, qaTaskId, qaMeetingIds]);

  async function login(byToken: boolean, local?: { username: string; password: string }) {
    if (signing) return;
    setSigning(true);
    setError("");
    setAuthError("");
    try {
      if (byToken) {
        const value = draftToken.trim();
        const check = await fetch("/api/agent/mode", { headers: { Authorization: "Bearer " + value } });
        // A meeting-scoped token can ask questions but cannot list meetings.
        if (!check.ok && check.status !== 403) throw Error("令牌无效或已过期");
        const isScoped = check.status === 403;
        setScoped(isScoped);
        setToken(value);
        setAccess("token");
        setAuthName("令牌用户");
        recoveredOnce.current = false;
        writeSavedSession({ token: value, access: "token", authName: "令牌用户", scoped: isScoped });
      } else {
        const credentials = local ?? { username: username.trim(), password };
        const result = await readJson<{ access_token: string }>(
          await fetch("/api/auth/login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            redirect: "error",
            body: JSON.stringify(credentials),
          }),
        );
        let isScoped = false;
        try {
          const meRes = await fetch("/api/auth/me", {
            headers: { Authorization: `Bearer ${result.access_token}` },
          });
          if (meRes.ok) isScoped = Boolean((await meRes.json()).scoped);
        } catch {
          // Proceed with default non-scoped state; routes remain server-enforced.
        }
        setScoped(isScoped);
        setToken(result.access_token);
        setAccess("account");
        setAuthName(credentials.username);
        recoveredOnce.current = false;
        writeSavedSession({
          token: result.access_token,
          access: "account",
          authName: credentials.username,
          scoped: isScoped,
        });
      }
      setAuthOpen(false);
      if (taskId) setTaskError("");
      setDraftToken("");
    } catch (error) {
      setAuthError(friendly(error));
    } finally {
      setSigning(false);
      setPassword("");
    }
  }

  function clearSession() {
    askRequest.current?.abort();
    historyRequest.current?.abort();
    if (recorder.current?.state === "recording") recorder.current.stop();
    meetingRequest.current?.abort();
    writeSavedSession(null);
    recoveredOnce.current = false;
    setLoadingMeetings(false);
    setNextMeetingCursor(null);
    setRecentTasks([]);
    setTurns([]);
    setToken("");
    setAccess(null);
    setScoped(false);
    setAuthName("");
    setMeetings([]);
    qaMeetingRequest.current?.abort();
    setAllMeetings([]);
    setQaSearch("");
    setQaMeetings([]);
    setQaNextCursor(null);
    setLoadingQaMeetings(false);
    setActions([]);
    setActionSummary(undefined);
    setAllTags([]);
    setArchivedFilter("active");
    setStarredOnly(false);
    setTagFilter("");
    setDateFrom("");
    setDateTo("");
    setCompletedUpload(undefined);
    setUploadHotwords("");
    setLibrarySearch("");
    setMeeting("");
    setAnswer(undefined);
  }

  async function logout() {
    setError("");
    try {
      if (access === "account") {
        const response = await request("/api/auth/logout", { method: "POST" });
        if (!response.ok && response.status !== 401) await readJson(response);
      }
      stream.current?.abort();
      clearSession();
      setUploadMeeting("");
      setFile(undefined);
      setQuestion("");
      setTaskId("");
      setProgress(undefined);
      setTaskError("");
    } catch (error) {
      setError(friendly(error));
    }
  }

  async function follow(id: string, targetMeeting?: string) {
    stream.current?.abort();
    const controller = new AbortController();
    stream.current = controller;
    const result = await streamProgress(
      await request(`/api/process/tasks/${encodeURIComponent(id)}/events`, {
        signal: controller.signal,
      }),
      setProgress,
      () => {
        if (stream.current === controller) {
          clearSession();
          setAuthOpen(true);
          setAuthError("登录已过期，重新登录后可重连进度");
        }
      },
    );
    if (result.status === "succeeded" && result.index_status === "ready") {
      const name = (targetMeeting ?? uploadMeeting).trim();
      setCompletedUpload({ name, taskId: id });
      await loadMeetings(undefined, librarySearch);
      void loadAllMeetings();
      void loadQaMeetings();
    }
    void loadRecentTasks(false);
  }

  async function upload() {
    if (!file || !uploadMeeting.trim() || processing || taskId) return;
    setTaskError("");
    setProgress(undefined);
    setTaskId("");
    setProcessing(true);
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("meeting_id", uploadMeeting.trim());
      if (uploadHotwords.trim() && /\.(wav|mp3|m4a|mp4|webm)$/i.test(file.name)) form.append("asr_hotwords", uploadHotwords.trim());
      const result = await readJson<{ task_id: string }>(
        await request("/api/process/upload", { method: "POST", body: form }),
      );
      setTaskId(result.task_id);
      setMeeting(uploadMeeting.trim());
      await follow(result.task_id);
    } catch (e) {
      setTaskError(friendly(e));
    } finally {
      setProcessing(false);
    }
  }

  function stopMeter() {
    if (meterFrame.current != null) {
      cancelAnimationFrame(meterFrame.current);
      meterFrame.current = null;
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
    setMicLevel(0);
  }

  function startMeter(media: MediaStream) {
    stopMeter();
    try {
      const ctx = new AudioContext();
      const source = ctx.createMediaStreamSource(media);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      source.connect(analyser);
      audioCtxRef.current = ctx;
      const buffer = new Uint8Array(analyser.frequencyBinCount);
      const tick = () => {
        analyser.getByteFrequencyData(buffer);
        const avg = buffer.reduce((sum, v) => sum + v, 0) / Math.max(1, buffer.length);
        setMicLevel(Math.min(100, Math.round((avg / 128) * 100)));
        meterFrame.current = requestAnimationFrame(tick);
      };
      meterFrame.current = requestAnimationFrame(tick);
    } catch {
      // Optional visual meter.
    }
  }

  async function uploadPartWithRetry(base: string, part: number, blob: Blob, sessionId: string) {
    let lastError: unknown;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const body = new FormData();
        body.append("sequence", String(part));
        body.append("file", blob, `segment-${part}.webm`);
        await readJson(await request(`${base}/parts`, { method: "POST", body }));
        await markChunkUploaded(sessionId, part);
        return;
      } catch (err) {
        lastError = err;
        if (attempt < 2) await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
      }
    }
    throw lastError;
  }

  function togglePauseRecording() {
    const capture = recorder.current;
    if (!capture) return;
    if (capture.state === "recording") {
      capture.pause();
      pausedAccum.current += (Date.now() - recordingSince) / 1000;
      setRecordingElapsed(pausedAccum.current);
      setRecordingPaused(true);
    } else if (capture.state === "paused") {
      capture.resume();
      setRecordingSince(Date.now());
      setRecordingPaused(false);
    }
  }

  async function retryBackupUpload() {
    if (syncingBackup || !backupChunks.length) return;
    setSyncingBackup(true);
    setTaskError("");
    try {
      const bySession = new Map<string, BackupChunk[]>();
      for (const item of backupChunks) {
        const list = bySession.get(item.sessionId) || [];
        list.push(item);
        bySession.set(item.sessionId, list);
      }
      for (const [sessionId, chunks] of bySession) {
        const base = `/api/process/recordings/${encodeURIComponent(sessionId)}`;
        for (const chunk of chunks.sort((a, b) => a.sequence - b.sequence)) {
          await uploadPartWithRetry(base, chunk.sequence, chunk.blob, sessionId);
        }
        const allForSession = (await listAllBackupChunks()).filter((c) => c.sessionId === sessionId);
        const body = new FormData();
        body.append("expected_parts", String(allForSession.length));
        const res = await request(`${base}/finalize`, { method: "POST", body });
        const result = await readJson<{ task_id: string }>(res);
        await clearSessionBackup(sessionId);
        setUploadMeeting(chunks[0].meetingId);
        setTaskId(result.task_id);
        setMeeting(chunks[0].meetingId);
        await follow(result.task_id, chunks[0].meetingId);
      }
      await refreshBackupState();
    } catch (e) {
      setTaskError("断网备份补传失败：" + friendly(e));
    } finally {
      setSyncingBackup(false);
    }
  }

  async function discardBackup() {
    const ids = new Set(backupChunks.map((c) => c.sessionId));
    for (const id of ids) await clearSessionBackup(id);
    await refreshBackupState();
  }

  async function startRecording() {
    if (!uploadMeeting.trim() || processing || taskId) return;
    setTaskError("");
    setProgress(undefined);
    setTaskId("");
    setProcessing(true);
    pausedAccum.current = 0;
    setRecordingElapsed(0);
    setRecordingPaused(false);
    let media: MediaStream | undefined;
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined")
        throw Error("请在本机或安全连接下使用麦克风");
      const mimeType = ["audio/webm;codecs=opus", "audio/webm"].find((type) =>
        MediaRecorder.isTypeSupported(type),
      );
      if (!mimeType) throw Error("浏览器不支持录音，可上传已有文件");
      media = await navigator.mediaDevices.getUserMedia({ audio: true });
      const capture = new MediaRecorder(media, { mimeType });
      const meetingName = uploadMeeting.trim();
      const form = new FormData();
      form.append("meeting_id", meetingName);
      const session = await readJson<{ session_id: string }>(
        await request("/api/process/recordings", { method: "POST", body: form }),
      );
      const base = `/api/process/recordings/${encodeURIComponent(session.session_id)}`;
      let sequence = 0;
      let pending = Promise.resolve();
      let uploadError: Error | undefined;
      capture.ondataavailable = (event) => {
        if (!event.data.size) return;
        const part = sequence++;
        const blob = event.data;
        pending = pending
          .then(async () => {
            // Always persist locally first so drops or reloads can recover the audio.
            await saveBackupChunk({
              sessionId: session.session_id,
              meetingId: meetingName,
              sequence: part,
              blob,
              uploaded: false,
              createdAt: Date.now(),
            });
            if (uploadError) return;
            await uploadPartWithRetry(base, part, blob, session.session_id);
          })
          .catch((error) => {
            uploadError = error;
          });
      };
      capture.onstop = async () => {
        stopMeter();
        capture.stream.getTracks().forEach((track) => track.stop());
        recorder.current = null;
        setRecording(false);
        setRecordingPaused(false);
        try {
          await pending;
          if (uploadError) {
            await refreshBackupState();
            throw Error("部分录音分片上传失败，已暂存在本机，恢复网络后可点击“补传本机录音备份”。");
          }
          const body = new FormData();
          body.append("expected_parts", String(sequence));
          const result = await readJson<{ task_id: string }>(
            await request(`${base}/finalize`, {
              method: "POST",
              body,
            }),
          );
          await clearSessionBackup(session.session_id);
          await refreshBackupState();
          setTaskId(result.task_id);
          setMeeting(meetingName);
          await follow(result.task_id, meetingName);
        } catch (error) {
          setTaskError(friendly(error));
        } finally {
          setProcessing(false);
        }
      };
      recorder.current = capture;
      startMeter(media);
      capture.start(5000);
      setRecordingSince(Date.now());
      setRecording(true);
    } catch (error) {
      stopMeter();
      media?.getTracks().forEach((track) => track.stop());
      setTaskError(friendly(error));
      setProcessing(false);
    }
  }

  async function ask() {
    const trimmed = question.trim();
    if (!trimmed) return;
    const scope = meeting.trim();
    const controller = new AbortController();
    askRequest.current = controller;
    answerScope.current = scope;
    setError("");
    setAsking(true);
    setAnswerQuestion(trimmed);
    setAskedMeeting(scope);
    const history = turns
      .filter((turn) => turn.meeting_id === scope && (turn.task_id || "") === qaTaskId &&
        (turn.meeting_ids || []).join("\0") === qaMeetingIds.join("\0") && turn.status === "answered" && turn.answer)
      .slice(-4)
      .map((turn) => ({ question: turn.question, answer: turn.answer.slice(0, 1200) }));
    try {
      const result = await readJson<Answer>(
        await request("/api/agent/ask", {
          signal: controller.signal,
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question: trimmed, meeting_id: scope || null, task_id: qaTaskId || null,
            meeting_ids: qaMeetingIds.length ? qaMeetingIds : null, history }),
        }),
      );
      if (!controller.signal.aborted) {
        setAnswer(result);
        const turn: Turn = {
          turn_id: result.turn_id || `local-${Date.now()}`,
          meeting_id: scope,
          meeting_ids: qaMeetingIds,
          task_id: qaTaskId || null,
          question: trimmed,
          status: result.status,
          answer: result.answer,
          sources: result.sources || [],
          evidence_reason: result.evidence_reason,
          effective_question: result.effective_question,
          created_at: result.created_at || Date.now() / 1000,
          message: result.message,
        };
        setTurns((previous) => [...previous, turn]);
        if (result.status === "answered") setQuestion((current) => (current === question ? "" : current));
      }
    } catch (e) {
      if (!controller.signal.aborted) {
        const failed: Answer = { status: "error", message: friendly(e), answer: "", sources: [] };
        setAnswer(failed);
        setTurns((previous) => [
          ...previous,
          {
            turn_id: `err-${Date.now()}`,
            meeting_id: scope,
            meeting_ids: qaMeetingIds,
            task_id: qaTaskId || null,
            question: trimmed,
            status: "error",
            answer: "",
            sources: [],
            message: failed.message,
            created_at: Date.now() / 1000,
          },
        ]);
      }
    } finally {
      if (askRequest.current === controller) setAsking(false);
    }
  }

  async function deleteTurn(turnId: string) {
    if (turnId.startsWith("local-") || turnId.startsWith("err-")) {
      setTurns((previous) => previous.filter((item) => item.turn_id !== turnId));
      return;
    }
    try {
      const res = await request(`/api/agent/history/${encodeURIComponent(turnId)}`, { method: "DELETE" });
      if (!res.ok && res.status !== 404) await readJson(res);
      setTurns((previous) => previous.filter((item) => item.turn_id !== turnId));
    } catch (e) {
      setError(friendly(e));
    }
  }

  async function clearHistory() {
    try {
      const params = new URLSearchParams({ meeting_id: meeting.trim(), task_id: qaTaskId });
      qaMeetingIds.forEach((id) => params.append("meeting_ids", id));
      const res = await request(`/api/agent/history?${params}`, { method: "DELETE" });
      if (!res.ok) await readJson(res);
      setTurns([]);
      setAnswer(undefined);
      setAnswerQuestion("");
    } catch (e) {
      setError(friendly(e));
    }
  }

  async function renameMeeting(meetingId: string, newName: string) {
    const trimmed = newName.trim();
    if (!trimmed) throw Error("请输入会议名称");
    const updated = await readJson<Meeting>(
      await request(`/api/agent/meetings/${encodeURIComponent(meetingId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ meeting_name: trimmed }),
      }),
    );
    setMeetings((previous) =>
      previous.map((item) => (item.meeting_id === meetingId ? { ...item, ...updated } : item)),
    );
    setAllMeetings((previous) =>
      previous.map((item) => (item.meeting_id === meetingId ? { ...item, ...updated } : item)),
    );
    setQaMeetings(previous => previous.map(item => item.meeting_id === meetingId ? { ...item, ...updated } : item));
    return updated;
  }

  async function updateMeetingMeta(
    meetingId: string,
    patch: { archived?: boolean; starred?: boolean; tags?: string[] },
  ) {
    const updated = await readJson<{ meeting_id: string; archived: boolean; starred: boolean; tags: string[] }>(
      await request(`/api/agent/meetings/${encodeURIComponent(meetingId)}/meta`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      }),
    );
    setAllMeetings((previous) =>
      previous.map((item) => (item.meeting_id === meetingId ? { ...item, ...updated } : item)),
    );
    setMeetings((previous) => {
      const next = previous.map((item) => (item.meeting_id === meetingId ? { ...item, ...updated } : item));
      if (archivedFilter === "active" && patch.archived === true) {
        return next.filter((item) => item.meeting_id !== meetingId);
      }
      if (archivedFilter === "archived" && patch.archived === false) {
        return next.filter((item) => item.meeting_id !== meetingId);
      }
      if (starredOnly && patch.starred === false) {
        return next.filter((item) => item.meeting_id !== meetingId);
      }
      return next;
    });
    if (patch.tags !== undefined) void loadTags();
    return updated;
  }

  async function createAction(payload: {
    meeting_id: string;
    title: string;
    owner: string;
    due_date: string;
    status: string;
    related_item_id?: string;
  }) {
    const created = await readJson<ActionItem>(
      await request("/api/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }),
    );
    setActions((previous) => [created, ...previous]);
    await loadActions();
    return created;
  }

  async function updateAction(
    itemId: string,
    patch: { title?: string; owner?: string; due_date?: string; status?: string; progress_note?: string; related_item_id?: string; unlink?: boolean },
  ) {
    const updated = await readJson<ActionItem>(
      await request(`/api/actions/${encodeURIComponent(itemId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      }),
    );
    setActions((previous) => previous.map((item) => (item.item_id === itemId ? updated : item)));
    await loadActions();
    return updated;
  }

  async function deleteAction(itemId: string) {
    const res = await request(`/api/actions/${encodeURIComponent(itemId)}`, { method: "DELETE" });
    if (!res.ok && res.status !== 204) await readJson(res);
    setActions((previous) => previous.filter((item) => item.item_id !== itemId));
    await loadActions();
  }

  async function importActionsFromTask(targetTaskId: string) {
    const result = await readJson<{ added: number; skipped: number; items: ActionItem[] }>(
      await request(`/api/actions/import/${encodeURIComponent(targetTaskId)}`, { method: "POST" }),
    );
    if (result.items?.length) setActions((previous) => [...result.items, ...previous]);
    await loadActions();
    return result;
  }
  async function getActionProgress(itemId: string) {
    return readJson<ActionProgress>(await request(`/api/actions/${encodeURIComponent(itemId)}/progress`));
  }

  async function deleteMeeting(meetingId: string) {
    const res = await request(`/api/agent/meetings/${encodeURIComponent(meetingId)}`, {
      method: "DELETE",
    });
    if (!res.ok && res.status !== 204) await readJson(res);
    setMeetings((previous) => previous.filter((item) => item.meeting_id !== meetingId));
    setAllMeetings((previous) => previous.filter((item) => item.meeting_id !== meetingId));
    setQaMeetings(previous => previous.filter(item => item.meeting_id !== meetingId));
    setActions((previous) => previous.filter((item) => item.meeting_id !== meetingId));
    if (meeting.trim() === meetingId) {
      setMeeting("");
      setTurns([]);
      setAnswer(undefined);
    }
    if (qaMeetingIds.includes(meetingId)) setQaMeetingIds(qaMeetingIds.filter((id) => id !== meetingId));
    void loadActions();
    void loadRecentTasks(false);
    void loadTags();
  }

  async function trackTask(task: RecentTask) {
    setUploadMeeting(task.meeting_id);
    setTaskId(task.task_id);
    setTaskError("");
    setProgress({
      stage: task.stage,
      progress: task.progress,
      status: task.status,
      index_status: task.index_status,
      done: task.status === "failed" || (task.status === "succeeded" && (task.index_status === "ready" || task.index_status === "failed")),
    });
    if (task.status === "queued" || task.status === "running" || (task.status === "succeeded" && task.index_status !== "ready" && task.index_status !== "failed")) {
      setProcessing(true);
      try {
        await follow(task.task_id, task.meeting_id);
      } catch (e) {
        setTaskError(friendly(e));
      } finally {
        setProcessing(false);
      }
    }
  }

  async function reconnect() {
    setProcessing(true);
    setTaskError("");
    try {
      await follow(taskId);
    } catch (e) {
      setTaskError(friendly(e));
    } finally {
      setProcessing(false);
    }
  }

  async function retryIndex() {
    if (!taskId || processing) return;
    setProcessing(true);
    setTaskError("");
    try {
      await readJson(await request(`/api/process/tasks/${encodeURIComponent(taskId)}/index/retry`, { method: "POST" }));
      setProgress((current) => current ? { ...current, index_status: "queued", done: false } : current);
      await follow(taskId);
    } catch (error) {
      setTaskError(friendly(error));
    } finally {
      setProcessing(false);
    }
  }

  function refresh(more = false) {
    if (!access) {
      setAuthOpen(true);
      return;
    }
    setError("");
    void loadMeetings(more ? (nextMeetingCursor ?? undefined) : undefined).catch((e) =>
      setError(friendly(e)),
    );
    if (!more) {
      void loadAllMeetings();
      void loadQaMeetings();
    }
  }

  function resetTask() {
    if (processing) return;
    setTaskError("");
    setProgress(undefined);
    setTaskId("");
    setFile(undefined);
    setUploadMeeting("");
    setUploadHotwords("");
  }

  return {
    request,
    authOpen,
    setAuthOpen,
    authError,
    setAuthError,
    signing,
    access,
    scoped,
    authName,
    username,
    setUsername,
    password,
    setPassword,
    draftToken,
    setDraftToken,
    login,
    logout,
    question,
    setQuestion,
    answer,
    turns,
    loadingHistory,
    deleteTurn,
    clearHistory,
    asking,
    ask,
    answerQuestion,
    askedMeeting,
    meeting,
    setMeeting,
    qaTaskId,
    qaMeetingIds,
    setQaMeetingIds,
    meetings,
    allMeetings,
    qaSearch,
    setQaSearch,
    qaMeetings,
    qaNextCursor,
    loadingQaMeetings,
    loadQaMeetings,
    renameMeeting,
    updateMeetingMeta,
    deleteMeeting,
    archivedFilter,
    setArchivedFilter,
    starredOnly,
    setStarredOnly,
    tagFilter,
    setTagFilter,
    dateFrom,
    setDateFrom,
    dateTo,
    setDateTo,
    allTags,
    actions,
    actionSummary,
    getActionProgress,
    loadingActions,
    loadActions,
    createAction,
    updateAction,
    deleteAction,
    importActionsFromTask,
    recentTasks,
    loadingTasks,
    loadRecentTasks,
    trackTask,
    librarySearch,
    setLibrarySearch,
    loadingMeetings,
    nextMeetingCursor,
    refresh,
    error,
    setError,
    file,
    setFile,
    uploadMeeting,
    setUploadMeeting,
    uploadHotwords,
    setUploadHotwords,
    upload,
    recording,
    recordingPaused,
    recordingElapsed,
    recordingSince,
    micLevel,
    backupChunks,
    syncingBackup,
    togglePauseRecording,
    retryBackupUpload,
    discardBackup,
    startRecording,
    stopRecording: () => {
      if (recorder.current && (recorder.current.state === "recording" || recorder.current.state === "paused")) {
        recorder.current.stop();
      }
    },
    processing,
    progress,
    taskId,
    completedUpload,
    taskError,
    reconnect,
    retryIndex,
    resetTask,
  };
}

export type Workspace = ReturnType<typeof useWorkspace>;
