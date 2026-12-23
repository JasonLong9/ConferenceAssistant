import { useEffect, useRef, useState } from "react";
import { clock } from "./display";
import { Alert, Button, Input, Modal, Progress, Segmented } from "antd";
import {
  AudioOutlined,
  CloudUploadOutlined,
  FileOutlined,
  KeyOutlined,
  LockOutlined,
  UserOutlined,
} from "@ant-design/icons";
import type { Workspace } from "./useWorkspace";

export function Login({ w }: { w: Workspace }) {
  const [kind, setKind] = useState("账号登录");
  const byToken = kind === "访问令牌";
  const picker = useRef<HTMLInputElement>(null);
  const localLogin = location.origin === "http://127.0.0.1:8090";
  async function useLoginFile(file: File) {
    try {
      if (!localLogin || file.size > 2048) throw Error();
      const lines = (await file.text()).trim().split(/\r?\n/);
      if (
        lines.length !== 3 ||
        lines[0] !== location.origin + "/app/" ||
        !/^Username: [a-z0-9_.-]+$/.test(lines[1]) ||
        !/^Password: .+$/.test(lines[2])
      )
        throw Error();
      await w.login(false, { username: lines[1].slice(10), password: lines[2].slice(10) });
    } catch {
      w.setAuthError("请选用本机会议助手的 login.txt 登录文件。");
    }
  }
  function close() {
    if (w.signing) return;
    w.setAuthOpen(false);
    w.setAuthError("");
    w.setPassword("");
    w.setDraftToken("");
  }
  return (
    <Modal title="登录会议助手" open={w.authOpen} onCancel={close} footer={null} width={414} centered>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          void w.login(byToken);
        }}
      >
        <Segmented
          options={["账号登录", "访问令牌"]}
          value={kind}
          block
          disabled={w.signing}
          onChange={(v) => {
            setKind(v);
            w.setAuthError("");
          }}
        />
        {byToken ? (
          <label>
            访问令牌
            <Input.Password
              prefix={<KeyOutlined />}
              aria-label="输入访问令牌"
              autoComplete="off"
              placeholder="粘贴访问令牌"
              value={w.draftToken}
              onChange={(e) => w.setDraftToken(e.target.value)}
            />
          </label>
        ) : (
          <>
            {localLogin && (
              <details className="local-signin">
                <summary>使用本机登录文件</summary>
                <input
                  type="file"
                  accept=".txt"
                  ref={picker}
                  hidden
                  aria-label="本机登录文件"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    e.target.value = "";
                    if (file) void useLoginFile(file);
                  }}
                />
                <Button
                  block
                  disabled={w.signing}
                  icon={<FileOutlined />}
                  onClick={() => picker.current?.click()}
                >
                  选择本机登录文件
                </Button>
                <small>选择 login.txt 即可登录，无需手输密码。文件只在本机读取。</small>
                <details>
                  <summary>找不到登录文件？</summary>
                  <p>把下面的路径复制到文件选择窗口的“文件名”栏，按回车即可。</p>
                  <code>%LOCALAPPDATA%\ConferenceAssistant\LocalLogin\login.txt</code>
                </details>
              </details>
            )}
            <label>
              用户名
              <Input
                name="username"
                prefix={<UserOutlined />}
                aria-label="用户名"
                autoComplete="username"
                placeholder="请输入用户名"
                value={w.username}
                onChange={(e) => w.setUsername(e.target.value)}
              />
            </label>
            <label>
              密码
              <Input.Password
                name="password"
                prefix={<LockOutlined />}
                aria-label="密码"
                autoComplete="current-password"
                placeholder="请输入密码"
                value={w.password}
                onChange={(e) => w.setPassword(e.target.value)}
              />
            </label>
          </>
        )}
        {w.authError && <Alert type="error" showIcon message={w.authError} />}
        <Button
          type="primary"
          htmlType="submit"
          block
          loading={w.signing}
          disabled={byToken ? !w.draftToken.trim() : !w.username.trim() || !w.password}
        >
          登录
        </Button>
      </form>
    </Modal>
  );
}

export type CaptureMode = "录音" | "上传";
const stages: Record<string, string> = {
  queued: "等待处理",
  reading: "读取文件",
  transcribing: "转写音频",
  identifying_speakers: "区分发言人",
  summarizing: "正在整理会议纪要",
  indexing: "整理资料",
  retry_waiting: "等待重试",
  done: "处理完成",
};

export function TaskStatus({ w }: { w: Workspace }) {
  const p = w.progress;
  const failed = p?.status === "failed" || p?.index_status === "failed";
  const stage = failed
    ? p?.index_status === "failed" ? "原文与纪要已保存，会议入库失败" : "处理失败"
    : p?.index_status === "ready"
      ? "会议已整理完成"
      : p?.status === "succeeded"
        ? "正在整理会议资料"
        : p
          ? stages[p.stage] || "正在处理"
          : w.taskId
            ? "连接任务进度"
            : "正在准备资料";
  return (
    <div aria-live="polite" className="task">
      {w.taskError && <Alert showIcon type="error" message={w.taskError} />}
      {!w.recording && (p || w.processing) && (
        <>
          <span>{stage}</span>
          <Progress
            percent={p?.done ? p.progress : Math.min(p?.progress ?? 0, 99)}
            status={failed ? "exception" : p?.done ? "success" : "active"}
          />
        </>
      )}
      {w.taskId && !w.processing && !p?.done && (
        <>
          <Button onClick={w.reconnect}>重连进度</Button>
          <Button type="text" onClick={w.resetTask}>
            停止跟踪，保留后台任务
          </Button>
        </>
      )}
      {w.taskId && p?.index_status === "failed" && (
        <Button type="primary" loading={w.processing} onClick={w.retryIndex}>重新入库</Button>
      )}
    </div>
  );
}

function Timer({ since, elapsed, paused }: { since: number; elapsed: number; paused: boolean }) {
  const [seconds, setSeconds] = useState(() => (paused ? elapsed : elapsed + (Date.now() - since) / 1000));
  useEffect(() => {
    if (paused) {
      setSeconds(elapsed);
      return;
    }
    setSeconds(elapsed + (Date.now() - since) / 1000);
    const id = window.setInterval(() => setSeconds(elapsed + (Date.now() - since) / 1000), 500);
    return () => window.clearInterval(id);
  }, [since, elapsed, paused]);
  return (
    <div className={paused ? "timer paused" : "timer"}>
      <i />
      {clock(seconds)}
      {paused && <small className="pause-tag">已暂停</small>}
    </div>
  );
}

export function Capture({
  w,
  mode,
  close,
  onAsk,
  onView,
}: {
  w: Workspace;
  mode: CaptureMode | null;
  close: () => void;
  onAsk: () => void;
  onView: () => void;
}) {
  const audio = mode === "录音";
  const [drag, setDrag] = useState(false);
  const busy = w.processing;
  const submitted = busy || !!w.taskId;
  const [fileError, setFileError] = useState("");
  const formats = w.lightweightMode === "lite" ? ".txt,.md,.vtt,.srt" : ".txt,.md,.vtt,.srt,.wav,.mp3,.m4a,.mp4,.webm";
  useEffect(() => {
    if (!mode) {
      setFileError("");
      setDrag(false);
    }
  }, [mode]);
  function selectFile(files: FileList | null) {
    if (submitted || !files?.length) return;
    const file = files[0];
    const suffix = file.name.toLowerCase().match(/\.[^.]+$/)?.[0];
    const error = files.length > 1 ? "一次只能上传一个文件，请重新选择。"
      : !suffix || !formats.split(",").includes(suffix) ? "暂不支持这种格式，请选择下方列出的文件类型。"
      : !file.size ? "这个文件是空的，请选择有内容的文件。" : "";
    setFileError(error);
    w.setFile(error ? undefined : file);
  }
  const sameName =
    !submitted &&
    (w.allMeetings.length ? w.allMeetings : w.meetings).some(
      (item) => item.meeting_id === w.uploadMeeting.trim(),
    );
  return (
    <Modal
      open={!!mode && !w.authOpen}
      title={audio ? "会议录音" : "上传会议资料"}
      onCancel={close}
      centered
      footer={null}
      width={494}
      maskClosable={!busy}
      destroyOnHidden
    >
      <div className="stack">
        <label>
          会议名称
          <Input
            aria-label="会议名称"
            maxLength={200}
            placeholder="例如：周一项目例会"
            disabled={busy || !!w.taskId}
            value={w.uploadMeeting}
            onChange={(e) => w.setUploadMeeting(e.target.value)}
          />
        </label>
        {!submitted && <small className="notice">同名资料会更新原会议。处理时会将文字发送至配置的 AI 服务生成纪要。</small>}
        {!audio && !submitted && w.file && /\.(wav|mp3|m4a|mp4|webm)$/i.test(w.file.name) && <label>
          专名词表（可选）
          <Input.TextArea aria-label="专名词表" rows={2} maxLength={300} disabled={busy}
            value={w.uploadHotwords} onChange={e => w.setUploadHotwords(e.target.value)}
            placeholder="例如：项目名称、参会人员姓名、产品品牌，以逗号分隔" />
          <small className="notice">帮助识别这份录音中的专有名词。</small>
        </label>}
        {sameName && <Alert showIcon type="warning" message="会议库已有同名会议。要保留两场会议，请修改名称。" />}
        {w.backupChunks.length > 0 && !w.recording && (
          <Alert
            showIcon
            type="warning"
            message={`检测到 ${w.backupChunks.length} 个未上传的本机录音分片`}
            description="网络恢复后可直接补传，避免丢失录音。"
            action={
              <div className="backup-actions">
                <Button size="small" type="primary" loading={w.syncingBackup} onClick={() => void w.retryBackupUpload()}>
                  补传备份
                </Button>
                <Button size="small" disabled={w.syncingBackup} onClick={() => void w.discardBackup()}>
                  丢弃
                </Button>
              </div>
            }
          />
        )}
        {fileError && !audio && <Alert type="error" showIcon message={fileError} />}
        {submitted && !w.recording ? null : audio ? (
          <div className="record-box">
            {w.recording ? (
              <>
                <Timer since={w.recordingSince} elapsed={w.recordingElapsed} paused={w.recordingPaused} />
                <div className="mic-meter" aria-label="麦克风音量">
                  <div style={{ width: `${w.recordingPaused ? 0 : w.micLevel}%` }} />
                </div>
              </>
            ) : (
              <AudioOutlined />
            )}
            {w.recording
              ? w.recordingPaused
                ? "录音已暂停，点击“继续录音”恢复采集。"
                : "关闭窗口后继续录音，分片自动备份到本机。"
              : "使用当前设备的麦克风录音（支持暂停与断网保护）"}
          </div>
        ) : (
          <div
            className={"drop" + (drag ? " dragging" : "")}
            onDragOver={(e) => {
              e.preventDefault();
              setDrag(true);
            }}
            onDragLeave={() => setDrag(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDrag(false);
              selectFile(e.dataTransfer.files);
            }}
          >
            <input
              type="file"
              aria-label="会议文件"
              disabled={busy}
              accept={formats}
              onChange={(e) => {
                selectFile(e.target.files);
                e.target.value = "";
              }}
            />
            {w.file ? (
              <>
                <FileOutlined />
                <strong>{w.file.name}</strong>
                <small>{w.file.size < 1048576 ? Math.ceil(w.file.size / 1024) + " KB" : (w.file.size / 1048576).toFixed(2) + " MB"} · 点击更换文件</small>
              </>
            ) : (
              <>
                <CloudUploadOutlined />
                <strong>点击选择文件，或拖放到这里</strong>
                <small>TXT、MD、VTT、SRT、WAV、MP3、M4A、MP4、WebM</small>
              </>
            )}
          </div>
        )}
        <TaskStatus w={w} />
        {busy && !w.recording && w.taskId && (
          <Button onClick={close}>后台处理</Button>
        )}
        {(!submitted || w.recording) &&
          (w.recording ? (
            <div className="record-controls">
              <Button onClick={w.togglePauseRecording}>
                {w.recordingPaused ? "继续录音" : "暂停录音"}
              </Button>
              <Button danger type="primary" onClick={w.stopRecording}>
                结束并处理
              </Button>
            </div>
          ) : (
            <Button
              type="primary"
              loading={busy}
              disabled={busy || !w.uploadMeeting.trim() || (!audio && !w.file)}
              onClick={audio ? w.startRecording : w.upload}
            >
              {audio ? "开始录音" : "上传并处理"}
            </Button>
          ))}
        {w.progress?.done && w.progress.index_status !== "ready" && (
          <Button onClick={w.resetTask}>重新选择资料</Button>
        )}
        {!busy && w.progress?.index_status === "ready" && (
          <>
            <Button type="primary" onClick={onView}>
              查看会议详情
            </Button>
            <Button onClick={onAsk}>就这场会议提问</Button>
          </>
        )}
      </div>
    </Modal>
  );
}
