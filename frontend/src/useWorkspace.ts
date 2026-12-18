import { useCallback, useEffect, useRef, useState } from "react";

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
  line_start?: number;
  line_end?: number;
};
export type AudioLocation = { taskId: string; start: number };
type Answer = { status: string; answer: string; sources: Source[] };
type Meeting = { meeting_id: string; meeting_name: string };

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

  const [meeting, setMeeting] = useState("");
  const [uploadMeeting, setUploadMeeting] = useState("");
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [nextMeetingCursor, setNextMeetingCursor] = useState<string | null>(null);
  const [loadingMeetings, setLoadingMeetings] = useState(false);
  const meetingRequest = useRef<AbortController | null>(null);
  const [file, setFile] = useState<File>();
  const [question, setQuestion] = useState("");
  const [progress, setProgress] = useState<ProgressEvent>();
  const [taskId, setTaskId] = useState("");
  const [answer, setAnswer] = useState<Answer>();
  const [processing, setProcessing] = useState(false);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState("");
  const stream = useRef<AbortController | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const [recording, setRecording] = useState(false);
  const askRequest = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      askRequest.current?.abort();
      stream.current?.abort();
      meetingRequest.current?.abort();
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

  async function loadMeetings(cursor?: string) {
    meetingRequest.current?.abort();
    const controller = new AbortController();
    meetingRequest.current = controller;
    const params = new URLSearchParams({ limit: "50" });
    if (cursor) params.set("cursor", cursor);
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

  // A public deployment can serve the workspace without authentication.
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/agent/mode", { signal: controller.signal })
      .then((r) => {
        if (r.ok && !controller.signal.aborted) setAccess((current) => current ?? "anonymous");
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (access && !scoped) void loadMeetings().catch((e) => setError(friendly(e)));
    return () => meetingRequest.current?.abort();
  }, [access, token, scoped]);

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
        setScoped(check.status === 403);
        setToken(value);
        setAccess("token");
        setAuthName("令牌用户");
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
        setToken(result.access_token);
        setAccess("account");
        setAuthName(credentials.username);
      }
      setAuthOpen(false);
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
    if (recorder.current?.state === "recording") recorder.current.stop();
    meetingRequest.current?.abort();
    setLoadingMeetings(false);
    setNextMeetingCursor(null);
    setToken("");
    setAccess(null);
    setScoped(false);
    setAuthName("");
    setMeetings([]);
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

  async function follow(id: string) {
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
      await loadMeetings();
    }
  }

  async function upload() {
    if (!file || !uploadMeeting.trim()) return;
    setTaskError("");
    setProgress(undefined);
    setTaskId("");
    setProcessing(true);
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("meeting_id", uploadMeeting.trim());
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

  async function startRecording() {
    if (!uploadMeeting.trim()) return;
    setTaskError("");
    setProgress(undefined);
    setTaskId("");
    setProcessing(true);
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
      const form = new FormData();
      form.append("meeting_id", uploadMeeting.trim());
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
        pending = pending
          .then(async () => {
            if (uploadError) return;
            const body = new FormData();
            body.append("sequence", String(part));
            body.append("file", event.data, `segment-${part}.webm`);
            await readJson(await request(`${base}/parts`, { method: "POST", body }));
          })
          .catch((error) => {
            uploadError = error;
          });
      };
      capture.onstop = async () => {
        capture.stream.getTracks().forEach((track) => track.stop());
        recorder.current = null;
        setRecording(false);
        try {
          await pending;
          if (uploadError) throw uploadError;
          const body = new FormData();
          body.append("expected_parts", String(sequence));
          const result = await readJson<{ task_id: string }>(
            await request(`${base}/finalize`, {
              method: "POST",
              body,
            }),
          );
          setTaskId(result.task_id);
          setMeeting(uploadMeeting.trim());
          await follow(result.task_id);
        } catch (error) {
          setTaskError(friendly(error));
        } finally {
          setProcessing(false);
        }
      };
      recorder.current = capture;
      capture.start(5000);
      setRecording(true);
    } catch (error) {
      media?.getTracks().forEach((track) => track.stop());
      setTaskError(friendly(error));
      setProcessing(false);
    }
  }

  async function ask() {
    const controller = new AbortController();
    askRequest.current = controller;
    setError("");
    setAnswer(undefined);
    setAsking(true);
    setAnswerQuestion(question.trim());
    setAskedMeeting(meeting.trim());
    try {
      const result = await readJson<Answer>(
        await request("/api/agent/ask", {
          signal: controller.signal,
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question: question.trim(), meeting_id: meeting.trim() || null }),
        }),
      );
      if (!controller.signal.aborted) {
        setAnswer(result);
        if (result.status === "answered") setQuestion((current) => (current === question ? "" : current));
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(friendly(e));
    } finally {
      setAsking(false);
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
  }

  function resetTask() {
    if (processing) return;
    setTaskError("");
    setProgress(undefined);
    setTaskId("");
    setFile(undefined);
    setUploadMeeting("");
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
    asking,
    ask,
    answerQuestion,
    askedMeeting,
    meeting,
    setMeeting,
    meetings,
    loadingMeetings,
    nextMeetingCursor,
    refresh,
    error,
    setError,
    file,
    setFile,
    uploadMeeting,
    setUploadMeeting,
    upload,
    recording,
    startRecording,
    stopRecording: () => {
      if (recorder.current?.state === "recording") recorder.current.stop();
    },
    processing,
    progress,
    taskId,
    taskError,
    reconnect,
    retryIndex,
    resetTask,
  };
}

export type Workspace = ReturnType<typeof useWorkspace>;
