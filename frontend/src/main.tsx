import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Alert, Button, Card, Input, Progress, Select, Space, Typography } from "antd";
import "./style.css";

type ProgressEvent = { stage: string; progress: number; status: string; index_status: string | null; done: boolean };
type Source = { chunk_id: string; content: string; meeting_name: string; speaker_id: string | null; start_time: number | null; end_time: number | null };
type Answer = { status: string; answer: string; sources: Source[] };
type Meeting = { meeting_id: string; meeting_name: string };

async function readJson<T>(response: Response): Promise<T> {
  const body = await response.json();
  if (!response.ok) throw Error(typeof body.detail === "string" ? body.detail : `HTTP ${response.status}`);
  return body;
}

async function streamProgress(response: Response, report: (event: ProgressEvent) => void, onAuthExpired: () => void) {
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
        const data = lines.find(line => line.startsWith("data: "));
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

function App() {
  const [token, setToken] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [signedIn, setSignedIn] = useState(false);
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
  useEffect(() => () => {
    stream.current?.abort();
    meetingRequest.current?.abort();
    recorder.current?.stream.getTracks().forEach(track => track.stop());
  }, []);

  function request(path: string, init: RequestInit = {}) {
    const headers = new Headers(init.headers);
    if (token.trim()) headers.set("Authorization", `Bearer ${token.trim()}`);
    return fetch(path, { ...init, headers });
  }

  async function loadMeetings(cursor?: string) {
    meetingRequest.current?.abort();
    const controller = new AbortController();
    meetingRequest.current = controller;
    const params = new URLSearchParams({ limit: "50" });
    if (cursor) params.set("cursor", cursor);
    setLoadingMeetings(true);
    try {
      const result = await readJson<{ meetings: Meeting[]; next_cursor: string | null }>(
        await request(`/api/agent/meetings/page?${params}`, { signal: controller.signal }));
      if (controller.signal.aborted) return;
      setMeetings(previous => {
        if (!cursor) return result.meetings;
        const known = new Set(previous.map(item => item.meeting_id));
        return [...previous, ...result.meetings.filter(item => !known.has(item.meeting_id))];
      });
      setNextMeetingCursor(result.next_cursor);
    } catch (error) {
      if (!controller.signal.aborted) throw error;
    } finally {
      if (meetingRequest.current === controller) setLoadingMeetings(false);
    }
  }

  async function login() {
    setError("");
    try {
      const result = await readJson<{ access_token: string }>(await fetch("/api/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: username.trim(), password }),
      }));
      clearSession();
      setToken(result.access_token);
      setSignedIn(true);
    } catch (error) { setError((error as Error).message); }
    finally { setPassword(""); }
  }

  function clearSession() {
    meetingRequest.current?.abort();
    setNextMeetingCursor(null);
    setToken(""); setSignedIn(false); setMeetings([]); setMeeting(""); setAnswer(undefined);
  }

  async function logout() {
    setError("");
    try {
      const response = await request("/api/auth/logout", { method: "POST" });
      if (!response.ok && response.status !== 401) await readJson(response);
      stream.current?.abort();
      clearSession();
    } catch (error) { setError((error as Error).message); }
  }

  async function follow(id: string) {
    stream.current?.abort();
    const controller = new AbortController();
    stream.current = controller;
    const result = await streamProgress(await request(`/api/process/tasks/${encodeURIComponent(id)}/events`, {
      signal: controller.signal,
    }), setProgress, () => {
      if (stream.current === controller) clearSession();
    });
    if (result.status === "succeeded" && result.index_status === "ready") {
      await loadMeetings();
    }
  }

  async function upload() {
    if (!file || !uploadMeeting.trim()) return;
    setError(""); setProgress(undefined); setTaskId(""); setProcessing(true);
    try {
      const form = new FormData();
      form.append("file", file); form.append("meeting_id", uploadMeeting.trim());
      const result = await readJson<{ task_id: string }>(await request("/api/process/upload", { method: "POST", body: form }));
      setTaskId(result.task_id); setMeeting(uploadMeeting.trim());
      await follow(result.task_id);
    } catch (e) { setError((e as Error).message); }
    finally { setProcessing(false); }
  }

  async function startRecording() {
    if (!uploadMeeting.trim()) return;
    setError(""); setProgress(undefined); setTaskId(""); setProcessing(true);
    let media: MediaStream | undefined;
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw Error("麦克风录音需要本机或 HTTPS 环境");
      const mimeType = ["audio/webm;codecs=opus", "audio/webm"]
        .find(type => MediaRecorder.isTypeSupported(type));
      if (!mimeType) throw Error("浏览器不支持 WebM 录音，可上传已有文件");
      media = await navigator.mediaDevices.getUserMedia({ audio: true });
      const capture = new MediaRecorder(media, { mimeType });
      const form = new FormData();
      form.append("meeting_id", uploadMeeting.trim());
      const session = await readJson<{ session_id: string }>(
        await request("/api/process/recordings", { method: "POST", body: form }));
      const base = `/api/process/recordings/${encodeURIComponent(session.session_id)}`;
      let sequence = 0;
      let pending = Promise.resolve();
      let uploadError: Error | undefined;
      capture.ondataavailable = event => {
        if (!event.data.size) return;
        const part = sequence++;
        pending = pending.then(async () => {
          if (uploadError) return;
          const body = new FormData();
          body.append("sequence", String(part));
          body.append("file", event.data, `segment-${part}.webm`);
          await readJson(await request(`${base}/parts`, { method: "POST", body }));
        }).catch(error => { uploadError = error; });
      };
      capture.onstop = async () => {
        capture.stream.getTracks().forEach(track => track.stop());
        recorder.current = null; setRecording(false);
        try {
          await pending;
          if (uploadError) throw uploadError;
          const body = new FormData();
          body.append("expected_parts", String(sequence));
          const result = await readJson<{ task_id: string }>(await request(`${base}/finalize`, {
            method: "POST", body,
          }));
          setTaskId(result.task_id); setMeeting(uploadMeeting.trim());
          await follow(result.task_id);
        } catch (error) { setError((error as Error).message); }
        finally { setProcessing(false); }
      };
      recorder.current = capture;
      capture.start(5000);
      setRecording(true);
    } catch (error) {
      media?.getTracks().forEach(track => track.stop());
      setError((error as Error).message); setProcessing(false);
    }
  }

  async function ask() {
    setError(""); setAnswer(undefined); setAsking(true);
    try {
      setAnswer(await readJson<Answer>(await request("/api/agent/ask", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: question.trim(), meeting_id: meeting.trim() || null }),
      })));
    } catch (e) { setError((e as Error).message); }
    finally { setAsking(false); }
  }

  const failed = progress?.status === "failed" || progress?.index_status === "failed";
  return <main>
    <Typography.Title level={1}>ConferenceAssistant</Typography.Title>
    <div className="credentials">
      {signedIn ? <Button onClick={logout}>退出登录</Button> : <>
        <Input aria-label="用户名" placeholder="用户名" autoComplete="username" value={username}
          onChange={e => setUsername(e.target.value)} />
        <Input.Password aria-label="密码" placeholder="密码" autoComplete="current-password" value={password}
          onChange={e => setPassword(e.target.value)} onPressEnter={() => { if (username.trim() && password) void login(); }} />
        <Button disabled={!username.trim() || !password} onClick={login}>登录</Button>
      </>}
    </div>
    <div className="credentials">
      {!signedIn && <Input.Password aria-label="访问令牌" placeholder="访问令牌" value={token} onChange={e => {
        clearSession(); setToken(e.target.value);
      }} />}
      <Button loading={loadingMeetings} onClick={() => { setError(""); void loadMeetings().catch(e => setError(e.message)); }}>加载会议</Button>
      {nextMeetingCursor && <Button disabled={loadingMeetings} onClick={() => {
        setError(""); void loadMeetings(nextMeetingCursor).catch(e => setError(e.message));
      }}>加载更多会议</Button>}
    </div>
    {error && <Alert type="error" showIcon message={error} />}
    <Card title="上传会议资料">
      <Space direction="vertical" className="wide">
        <Input aria-label="上传会议 ID" placeholder="会议 ID" value={uploadMeeting} onChange={e => setUploadMeeting(e.target.value)} />
        <input type="file" aria-label="会议文件" accept=".txt,.md,.vtt,.srt,.wav,.mp3,.m4a,.mp4,.webm" onChange={e => setFile(e.target.files?.[0])} />
        <Space><Button type="primary" disabled={processing || !file || !uploadMeeting.trim()} onClick={upload}>上传并处理</Button>
        {recording
          ? <Button danger onClick={() => recorder.current?.stop()}>结束录音</Button>
          : <Button disabled={processing || !uploadMeeting.trim()} onClick={startRecording}>开始录音</Button>}
        {taskId && !processing && !progress?.done && <Button onClick={async () => {
          setProcessing(true); setError("");
          try { await follow(taskId); } catch (e) { setError((e as Error).message); } finally { setProcessing(false); }
        }}>重连进度</Button>}</Space>
        {progress && <><Progress percent={progress.progress} status={failed ? "exception" : progress.done ? "success" : "active"} />
          <span>{failed ? "处理失败" : progress.index_status === "ready" ? "已入库，可提问" : progress.status === "succeeded" ? "等待检索索引" : progress.stage}</span></>}
      </Space>
    </Card>
    <Card title="会议问答">
      <Space direction="vertical" className="wide">
        <Select aria-label="选择会议" allowClear placeholder="选择会议，留空为授权范围内全部会议"
          value={meeting || undefined} options={meetings.map(m => ({ value: m.meeting_id, label: m.meeting_name }))}
          onChange={value => setMeeting(value || "")} className="wide" />
        <Input aria-label="查询会议 ID" placeholder="会议 ID（可直接输入）" value={meeting} onChange={e => setMeeting(e.target.value)} />
        <Input.TextArea aria-label="问题" rows={3} value={question} onChange={e => setQuestion(e.target.value)} />
        <Button type="primary" loading={asking} disabled={!question.trim()} onClick={ask}>提问</Button>
        {answer?.status === "answered" && <Typography.Paragraph className="answer">{answer.answer}</Typography.Paragraph>}
        {answer?.status === "abstained" && <Alert type="info" message="会议资料不足以回答该问题。" />}
        {answer?.status === "error" && <Alert type="error" message="模型或检索服务暂不可用。" />}
        {answer?.sources.map((source, i) => <details key={source.chunk_id}><summary>
          资料 {i + 1} · {source.meeting_name || meeting} {source.speaker_id && `· ${source.speaker_id}`}
          {source.start_time != null && source.end_time != null && ` · ${source.start_time.toFixed(1)}–${source.end_time.toFixed(1)} 秒`}
        </summary><p>{source.content}</p></details>)}
      </Space>
    </Card>
  </main>;
}

createRoot(document.getElementById("root")!).render(<App />);
