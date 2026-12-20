import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Alert, Avatar, Badge, Button, ConfigProvider, Drawer, Dropdown, Input, Modal, Popconfirm, Progress, Select, Spin, Tooltip, message } from "antd";
import zhCN from "antd/locale/zh_CN";
import {
  AppstoreOutlined,
  ArrowRightOutlined,
  ArrowUpOutlined,
  AudioOutlined,
  CalendarOutlined,
  CheckSquareOutlined,
  CloudUploadOutlined,
  CopyOutlined,
  DeleteOutlined,
  DownOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  HistoryOutlined,
  LogoutOutlined,
  QuestionCircleOutlined,
  ReloadOutlined,
  RightOutlined,
  SearchOutlined,
  UserOutlined,
  BulbOutlined,
  MessageOutlined,
  EditOutlined,
} from "@ant-design/icons";
import { useWorkspace, type AudioLocation, type RecentTask, type Workspace } from "./useWorkspace";
import { Capture, type CaptureMode, Login } from "./Dialogs";
import { EmptyFolder, Microphone, Spark } from "./Artwork";
import { MeetingDetail } from "./MeetingDetail";
import { ResponseText, titleOf } from "./display";
import logo from "../public-logo.svg";
import "./style.css";

const tabs = ["工作台", "会议库", "AI 问答"] as const;
type Page = (typeof tabs)[number];
const icons = [<AppstoreOutlined />, <FolderOpenOutlined />, <Spark />];
const suggestions = [
  { icon: <FileTextOutlined />, text: "总结会议的核心内容" },
  { icon: <CheckSquareOutlined />, text: "有哪些待办事项和负责人？" },
  { icon: <BulbOutlined />, text: "会议中做出了哪些关键决策？" },
];

function formatMeetingTime(value?: string) {
  if (!value) return "查看会议详情";
  const parsed = new Date(value.includes("T") ? value : value.replace(" ", "T"));
  if (Number.isNaN(parsed.getTime())) return "查看会议详情";
  return parsed.toLocaleString("zh-CN", { dateStyle: "medium", timeStyle: "short" });
}

const taskStageLabel: Record<string, string> = {
  queued: "等待处理",
  reading: "读取文件",
  transcribing: "转写音频",
  identifying_speakers: "区分发言人",
  summarizing: "整理纪要",
  indexing: "写入索引",
  retry_waiting: "等待重试",
  done: "已完成",
};

function Meetings({
  w,
  full,
  change,
  open,
  view,
  onRename,
  onDelete,
}: {
  w: Workspace;
  full: boolean;
  change: (page: Page) => void;
  open: (id: string) => void;
  view: (id: string) => void;
  onRename: (id: string, currentName: string) => void;
  onDelete: (id: string) => void;
}) {
  const search = w.librarySearch;
  const list = full ? w.meetings : w.meetings.slice(0, 5);
  return (
    <section className="panel library">
      <div className="panel-head">
        <h2>
          <span className="badge folder">
            <FolderOpenOutlined />
          </span>
          {full ? "会议库" : "我的会议"}
        </h2>
        {full ? (
          <Button
            icon={<ReloadOutlined />}
            loading={w.loadingMeetings}
            disabled={w.scoped}
            onClick={() => w.refresh()}
          >
            刷新会议
          </Button>
        ) : (
          <button className="link" onClick={() => change("会议库")}>
            查看全部 <RightOutlined />
          </button>
        )}
      </div>
      {full && (
        <Input
          prefix={<SearchOutlined />}
          aria-label="搜索会议"
          placeholder="按会议名称或编号搜索"
          value={search}
          onChange={(e) => w.setLibrarySearch(e.target.value)}
          allowClear
        />
      )}
      {w.loadingMeetings && !list.length ? (
        <div className="center">
          <Spin />
        </div>
      ) : list.length ? (
        <div className="meetings">
          {list.map((m) => (
            <div key={m.meeting_id} className="meeting-row">
              <button onClick={() => view(m.meeting_id)} className="meeting">
                <span className="doc">
                  <FileTextOutlined />
                </span>
                <span>
                  <b title={titleOf(m.meeting_name || m.meeting_id)}>{titleOf(m.meeting_name || m.meeting_id)}</b>
                  <small>{formatMeetingTime(m.updated_at)}</small>
                </span>
              </button>
              <div className="row-actions">
                <button className="open-chat" onClick={() => open(m.meeting_id)}>
                  <MessageOutlined /> 提问
                </button>
                {full && !w.scoped && (
                  <>
                    <Tooltip title="重命名">
                      <button
                        className="icon-act"
                        aria-label={`重命名 ${titleOf(m.meeting_name || m.meeting_id)}`}
                        onClick={() => onRename(m.meeting_id, m.meeting_name || m.meeting_id)}
                      >
                        <EditOutlined />
                      </button>
                    </Tooltip>
                    <Popconfirm
                      title="确定删除这场会议吗？"
                      description="将移除会议索引和相关问答记录。"
                      okText="删除"
                      cancelText="取消"
                      okButtonProps={{ danger: true }}
                      onConfirm={() => onDelete(m.meeting_id)}
                    >
                      <Tooltip title="删除">
                        <button
                          className="icon-act danger"
                          aria-label={`删除 ${titleOf(m.meeting_name || m.meeting_id)}`}
                        >
                          <DeleteOutlined />
                        </button>
                      </Tooltip>
                    </Popconfirm>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="center">
          <EmptyFolder />
          {!w.access ? (
            <>
              <b>登录后查看会议</b>
              <p>在这里管理会议资料，回顾会议内容</p>
              <Button
                onClick={() => {
                  change("会议库");
                  w.setAuthOpen(true);
                }}
              >
                登录查看会议库
              </Button>
            </>
          ) : w.scoped ? (
            <>
              <b>当前令牌仅支持问答</b>
              <Button onClick={() => change("AI 问答")}>前往提问</Button>
            </>
          ) : (
            <>
              <b>{full && search ? "未找到匹配的会议" : "暂无可用会议"}</b>
              <p>{full && search ? "试试其他名称或编号" : "完成录音或上传处理后，会议将显示在这里"}</p>
              {full && search && <Button onClick={() => w.setLibrarySearch("")}>清空搜索</Button>}
            </>
          )}
        </div>
      )}
      {full && w.nextMeetingCursor && (
        <Button loading={w.loadingMeetings} onClick={() => w.refresh(true)}>
          加载更多会议
        </Button>
      )}
    </section>
  );
}

function Assistant({
  w,
  full,
  expand,
  view,
}: {
  w: Workspace;
  full: boolean;
  expand: () => void;
  view: (id: string, audio?: AudioLocation) => void;
}) {
  const [byId, setById] = useState(false);
  const input = useRef<React.ComponentRef<typeof Input.TextArea>>(null);
  const manual = byId || w.scoped;
  const answer = w.answer;
  const ask = () => {
    if (!w.question.trim() || w.asking) return;
    if (!w.access) {
      w.setAuthOpen(true);
      return;
    }
    expand();
    void w.ask();
  };
  const scope = w.meeting.trim();
  const visibleTurns = w.turns.filter((turn) => turn.meeting_id === scope);
  const showResponse = full && (w.asking || visibleTurns.length > 0 || w.loadingHistory);
  const conversation = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (full && (w.asking || visibleTurns.length)) {
      const el = conversation.current;
      if (el) el.scrollTop = el.scrollHeight;
    }
  }, [full, w.asking, visibleTurns.length]);
  const copyAnswer = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      void message.success("已复制回答");
    } catch {
      void message.warning("复制失败，请手动选择文字");
    }
  };
  const choose = (text: string) => {
    w.setQuestion(text);
    input.current?.focus();
  };
  const scopeLabel = scope
    ? titleOf(w.meetings.find((m) => m.meeting_id === scope)?.meeting_name || scope)
    : "全部授权会议";
  return (
    <section className="panel assistant">
      <div className="panel-head">
        <h2>
          <span className="badge ai">
            <Spark />
          </span>
          AI 会议问答
        </h2>
        <div className="head-tools">
          {full && visibleTurns.length > 0 && (
            <Popconfirm
              title="确定清空当前对话记录吗？"
              description="不会影响会议原文和纪要。"
              okText="清空"
              cancelText="取消"
              okButtonProps={{ danger: true }}
              onConfirm={() => void w.clearHistory()}
            >
              <button className="link muted-link" disabled={w.asking}>
                <DeleteOutlined /> 清空对话
              </button>
            </Popconfirm>
          )}
          {w.scoped ? null : (
            <button className="link" onClick={() => setById(!byId)}>
              {byId ? <FolderOpenOutlined /> : <EditOutlined />}
              {byId ? "选择会议" : "输入会议名称"}
            </button>
          )}
        </div>
      </div>
      {manual ? (
        <Input
          aria-label="查询会议名称或编号"
          allowClear
          placeholder="输入会议名称或编号，留空查询全部会议"
          maxLength={200}
          value={w.meeting}
          onChange={(e) => w.setMeeting(e.target.value)}
        />
      ) : (
        <Select
          aria-label="选择会议"
          className="scope"
          allowClear
          showSearch
          placeholder="全部授权会议"
          optionFilterProp="label"
          suffixIcon={<DownOutlined />}
          prefix={<FolderOpenOutlined />}
          value={w.meeting || undefined}
          loading={w.loadingMeetings}
          options={w.meetings.map((m) => ({
            label: titleOf(m.meeting_name || m.meeting_id),
            value: m.meeting_id,
          }))}
          notFoundContent={!w.access ? "登录后可选择会议" : "暂无可用会议"}
          onChange={(v) => w.setMeeting(v || "")}
          popupRender={(menu) => (
            <>
              {menu}
              {w.nextMeetingCursor && (
                <Button type="text" block loading={w.loadingMeetings} onClick={() => w.refresh(true)}>
                  加载更多会议
                </Button>
              )}
            </>
          )}
        />
      )}
      {showResponse ? (
        <div className="conversation thread" aria-live="polite" ref={conversation}>
          {w.loadingHistory && !visibleTurns.length ? (
            <div className="center">
              <Spin size="small" />
            </div>
          ) : (
            visibleTurns.map((turn) => (
              <div key={turn.turn_id} className="turn">
                <div className="query">
                  <small>{scopeLabel}</small>
                  {turn.question}
                  {turn.effective_question && (
                    <em className="effective-query">按上文理解为：{turn.effective_question}</em>
                  )}
                </div>
                {turn.status === "answered" && (
                  <ResponseText
                    answer={turn}
                    meeting={scope}
                    openAudio={w.scoped ? undefined : view}
                  />
                )}
                {turn.status === "abstained" && (
                  <Alert
                    showIcon
                    type="info"
                    message="没有找到足够的原文依据"
                    description="请核对所选会议，或用原文中的关键词再问一次。"
                    action={
                      scope && !w.scoped ? (
                        <Button size="small" onClick={() => view(scope)}>
                          查看原文
                        </Button>
                      ) : undefined
                    }
                  />
                )}
                {turn.status === "error" && (
                  <Alert
                    showIcon
                    type="warning"
                    message={turn.message || "AI 暂时无法回答，请稍后再试。"}
                    action={
                      scope && !w.scoped ? (
                        <Button size="small" onClick={() => view(scope)}>
                          查看原文
                        </Button>
                      ) : null
                    }
                  />
                )}
                <div className="turn-actions">
                  {turn.status === "answered" && turn.answer && (
                    <button onClick={() => void copyAnswer(turn.answer)}>
                      <CopyOutlined /> 复制
                    </button>
                  )}
                  <button className="danger-text" onClick={() => void w.deleteTurn(turn.turn_id)}>
                    <DeleteOutlined /> 删除
                  </button>
                </div>
              </div>
            ))
          )}
          {w.asking && (
            <div className="turn">
              <div className="query">
                <small>{scopeLabel}</small>
                {w.answerQuestion}
              </div>
              <div className="thinking">
                <Spin size="small" /> 正在查阅会议原文并核对引用…
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="suggestions">
          <small>{w.meeting.trim() ? "试试这样问" : "选择一场会议查看摘要，或直接提问搜索全部会议"}</small>
          {suggestions.map(({ text, icon }) => (
            <button
              key={text}
              onClick={() => choose(text)}
            >
              {icon}
              {text}
              <ArrowRightOutlined />
            </button>
          ))}
        </div>
      )}
      {showResponse && !w.asking && <div className="quick-questions">
        {suggestions.map(({ text }, i) => (
          <button key={text} onClick={() => choose(text)}>{["看摘要", "查待办", "查决定"][i]}</button>
        ))}
      </div>}
      <div className="composer">
        <Input.TextArea
          ref={input}
          aria-label="问题"
          autoSize={{ minRows: 2, maxRows: 6 }}
          variant="borderless"
          value={w.question}
          maxLength={2000}
          onChange={(e) => w.setQuestion(e.target.value)}
          placeholder="输入你想了解的会议内容…"
          onPressEnter={(e) => {
            if (!e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              ask();
            }
          }}
        />
        <div>
          <small>{w.question.length >= 1800 ? w.question.length + " / 2000 字" : "Enter 发送 · Shift + Enter 换行"}</small>
          <Tooltip title="提问">
            <Button
              aria-label="提问"
              type="primary"
              icon={<ArrowUpOutlined />}
              loading={w.asking}
              disabled={!w.question.trim()}
              onClick={ask}
            />
          </Tooltip>
        </div>
      </div>
    </section>
  );
}

function App() {
  const w = useWorkspace();
  const [page, setPage] = useState<Page>(() => (location.hash === "#library" ? "会议库" : "工作台"));
  useEffect(() => {
    function enterLibrary() {
      if (location.hash !== "#library") return;
      setPage("会议库");
      setDetail("");
      if (!w.access) w.setAuthOpen(true);
      history.replaceState(null, "", location.pathname + location.search);
    }
    enterLibrary();
    window.addEventListener("hashchange", enterLibrary);
    return () => window.removeEventListener("hashchange", enterLibrary);
  }, [w.access, w.setAuthOpen]);
  const [help, setHelp] = useState(false);
  const [tasksOpen, setTasksOpen] = useState(false);
  const [renameTarget, setRenameTarget] = useState<{ id: string; name: string } | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [capture, setCapture] = useState<CaptureMode | null>(null);
  const [lastMode, setLastMode] = useState<CaptureMode>("上传");
  const [pending, setPending] = useState<CaptureMode | null>(null);
  const [detail, setDetail] = useState("");
  const [audioLocation, setAudioLocation] = useState<AudioLocation>();
  useEffect(() => {
    if (w.completedUpload && w.completedUpload.name === detail) setAudioLocation(undefined);
  }, [w.completedUpload]);
  const home = page === "工作台" && !detail;
  useEffect(() => {
    if (!w.access) setDetail("");
  }, [w.access]);
  const account = w.access === "account" || w.access === "token";
  const date = new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "long",
    day: "numeric",
    weekday: "long",
  })
    .format(new Date())
    .replace("星期", " · 星期");
  const change = (v: Page) => {
    setDetail("");
    setAudioLocation(undefined);
    setPage(v);
    window.scrollTo(0, 0);
  };
  function launch(mode: CaptureMode) {
    if (!inFlight) w.resetTask();
    if (!w.access) {
      setPending(mode);
      w.setAuthOpen(true);
      return;
    }
    setLastMode(mode);
    setCapture(mode);
  }
  useEffect(() => {
    if (!w.authOpen && pending) {
      if (w.access && !w.scoped) {
        setLastMode(pending);
        setCapture(pending);
      }
      setPending(null);
    }
  }, [w.authOpen, w.access, pending, w.scoped]);
  const open = (id: string) => {
    w.setMeeting(id);
    change("AI 问答");
  };
  const answerPosition = useRef(0);
  const view = (id: string, audio?: AudioLocation) => {
    if (audio) answerPosition.current = window.scrollY;
    setDetail(id);
    setAudioLocation(audio);
    setCapture(null);
    setPage("会议库");
    window.scrollTo(0, 0);
  };
  const returnToAnswer = () => {
    change("AI 问答");
    requestAnimationFrame(() => window.scrollTo(0, answerPosition.current));
  };
  const inFlight = w.processing || (!!w.taskId && !w.progress?.done);
  const attentionCount = w.recentTasks.filter(
    (task) =>
      task.status === "queued" ||
      task.status === "running" ||
      task.status === "failed" ||
      task.index_status === "failed" ||
      (task.status === "succeeded" && task.index_status !== "ready"),
  ).length;
  function openRename(id: string, currentName: string) {
    setRenameTarget({ id, name: currentName });
  }
  async function submitRename() {
    if (!renameTarget || !renameTarget.name.trim() || renaming) return;
    setRenaming(true);
    try {
      await w.renameMeeting(renameTarget.id, renameTarget.name);
      void message.success("会议名称已更新");
      setRenameTarget(null);
    } catch (e) {
      void message.error(e instanceof Error ? e.message : "重命名失败");
    } finally {
      setRenaming(false);
    }
  }
  async function handleDelete(id: string) {
    try {
      await w.deleteMeeting(id);
      if (detail === id) change("会议库");
      void message.success("已删除会议");
    } catch (e) {
      void message.error(e instanceof Error ? e.message : "删除失败");
    }
  }
  function handleTaskAction(task: RecentTask) {
    setTasksOpen(false);
    if (task.status === "succeeded" && task.index_status === "ready") {
      view(task.meeting_id);
      return;
    }
    void w.trackTask(task);
    setCapture("上传");
  }
  const actions = (
    <div className="actions">
      {inFlight ? (
        <Button
          type="primary"
          danger={w.recording}
          icon={lastMode === "录音" ? <AudioOutlined /> : <CloudUploadOutlined />}
          onClick={() => launch(lastMode)}
        >
          {w.recording ? "录音中 · 查看录音" : w.processing ? "查看处理进度" : "重连进度"}
        </Button>
      ) : w.scoped ? (
        <Button type="primary" onClick={() => change("AI 问答")}>
          前往提问
        </Button>
      ) : (
        <>
          <Button aria-label="开始录音" type="primary" icon={<AudioOutlined />} onClick={() => launch("录音")}>
            开始录音
          </Button>
          <Button aria-label="上传资料" icon={<CloudUploadOutlined />} onClick={() => launch("上传")}>
            上传资料
          </Button>
        </>
      )}
    </div>
  );
  return (
    <>
      <header>
        <div className="bar wrap">
          <button className="brand" onClick={() => change("工作台")}>
            <img src={logo} alt="" />
            会议助手
          </button>
          <nav aria-label="主导航">
            {tabs.map((t, i) => (
              <button
                key={t}
                aria-current={page === t ? "page" : undefined}
                onClick={() => {
                  change(t);
                  if (t === "会议库" && !w.access) w.setAuthOpen(true);
                }}
              >
                {icons[i]}
                {t}
              </button>
            ))}
          </nav>
          <div className="user">
            {account && !w.scoped && (
              <Tooltip title="最近任务">
                <Badge dot={attentionCount > 0} offset={[-4, 4]}>
                  <button
                    aria-label="最近任务"
                    onClick={() => {
                      setTasksOpen(true);
                      void w.loadRecentTasks(false);
                    }}
                  >
                    <HistoryOutlined />
                  </button>
                </Badge>
              </Tooltip>
            )}
            <Tooltip title="使用指南">
              <button aria-label="使用指南" onClick={() => setHelp(true)}>
                <QuestionCircleOutlined />
              </button>
            </Tooltip>
            <span className="line" />
            {account ? (
              <Dropdown
                trigger={["click"]}
                menu={{
                  items: [
                    {
                      key: "logout",
                      icon: <LogoutOutlined />,
                      label: "退出登录",
                      disabled: w.processing || w.asking,
                      onClick: () => {
                        setCapture(null);
                        void w.logout();
                      },
                    },
                  ],
                }}
              >
                <button className="profile">
                  <Avatar size={32}>{w.authName.slice(0, 1).toUpperCase()}</Avatar>
                  <b>{w.authName}</b>
                  <DownOutlined />
                </button>
              </Dropdown>
            ) : (
              <Button aria-label="登录" type="primary" icon={<UserOutlined />} onClick={() => w.setAuthOpen(true)}>
                登录
              </Button>
            )}
          </div>
        </div>
      </header>
      <main className={"wrap " + (home ? "home" : "detail")}>
        {home ? (
          <section className="hero">
            <Microphone />
            <div className="hero-copy">
              <div className="date">
                <CalendarOutlined />
                {date}
              </div>
              <h1>会议工作台</h1>
              <p>记录会议、整理资料，随时向 AI 提问。</p>
              {actions}
            </div>
          </section>
        ) : (
          <div className="subhead">
            <button className="link" onClick={() => change("工作台")}>
              工作台
            </button>
            <RightOutlined />
            {detail ? (
              <>
                <button className="link" onClick={() => change("会议库")}>
                  会议库
                </button>
                <RightOutlined />
                会议详情
                {audioLocation && w.answer && <button className="link back-answer" onClick={returnToAnswer}>返回问答</button>}
              </>
            ) : (
              page
            )}
            {actions}
          </div>
        )}
        {w.error && <Alert type="error" showIcon closable onClose={() => w.setError("")} message={w.error} />}
        {!capture && (!detail || detail !== w.uploadMeeting.trim() || w.progress?.index_status !== "ready") && w.taskId && w.progress?.done && (
          <Alert
            showIcon
            type={w.progress.index_status === "ready" ? "success" : "error"}
            message={w.progress.index_status === "ready" ? "会议已整理完成" : w.progress.index_status === "failed" ? "原文与纪要已保存，会议入库失败" : "会议处理失败"}
            action={w.progress.index_status === "ready" ? (
              <Button onClick={() => view(w.uploadMeeting.trim())}>查看会议详情</Button>
            ) : w.progress.index_status === "failed" ? (
              <Button loading={w.processing} onClick={w.retryIndex}>重新入库</Button>
            ) : <Button onClick={() => launch(lastMode)}>重新提交</Button>}
            closable
            onClose={w.resetTask}
          />
        )}
        {detail && w.access ? (
          <MeetingDetail
            key={JSON.stringify([detail, w.completedUpload?.name === detail ? w.completedUpload.taskId : null])}
            w={w}
            id={detail}
            audioLocation={audioLocation}
            ask={() => open(detail)}
            onRename={openRename}
            onDelete={(id) => void handleDelete(id)}
          />
        ) : (
          <div className="panels">
            {page !== "AI 问答" && (
              <Meetings
                w={w}
                full={!home}
                change={change}
                open={open}
                view={view}
                onRename={openRename}
                onDelete={(id) => void handleDelete(id)}
              />
            )}
            {page !== "会议库" && (
              <Assistant w={w} view={view} full={!home} expand={() => change("AI 问答")} />
            )}
          </div>
        )}
      </main>
      <Login w={w} />
      <Capture
        w={w}
        mode={capture}
        close={() => setCapture(null)}
        onView={() => view(w.uploadMeeting.trim())}
        onAsk={() => {
          setCapture(null);
          open(w.uploadMeeting.trim());
        }}
      />
      <Modal
        title="重命名会议"
        open={Boolean(renameTarget)}
        onCancel={() => !renaming && setRenameTarget(null)}
        onOk={() => void submitRename()}
        okText="保存"
        cancelText="取消"
        confirmLoading={renaming}
        okButtonProps={{ disabled: !renameTarget?.name.trim() }}
        centered
      >
        <Input
          aria-label="新会议名称"
          maxLength={200}
          value={renameTarget?.name || ""}
          onChange={(e) => setRenameTarget((old) => (old ? { ...old, name: e.target.value } : old))}
          onPressEnter={() => void submitRename()}
          placeholder="请输入新的会议名称"
        />
      </Modal>
      <Drawer
        title="最近任务"
        open={tasksOpen}
        onClose={() => setTasksOpen(false)}
        width={420}
        extra={
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={w.loadingTasks}
            onClick={() => void w.loadRecentTasks(false)}
          >
            刷新
          </Button>
        }
      >
        {w.loadingTasks && !w.recentTasks.length ? (
          <div className="center">
            <Spin />
          </div>
        ) : w.recentTasks.length ? (
          <div className="task-list">
            {w.recentTasks.map((task) => {
              const ready = task.status === "succeeded" && task.index_status === "ready";
              const failed = task.status === "failed" || task.index_status === "failed";
              const active = !ready && !failed;
              const statusText = ready
                ? "已完成"
                : task.index_status === "failed"
                  ? "入库失败"
                  : task.status === "failed"
                    ? "处理失败"
                    : taskStageLabel[task.stage] || "处理中";
              return (
                <div key={task.task_id} className="task-item">
                  <div className="task-item-head">
                    <b>{titleOf(task.meeting_id)}</b>
                    <span className={ready ? "tag ok" : failed ? "tag err" : "tag run"}>{statusText}</span>
                  </div>
                  <small>
                    {new Date(task.updated_at * 1000).toLocaleString("zh-CN", {
                      dateStyle: "short",
                      timeStyle: "short",
                    })}
                  </small>
                  {active && <Progress percent={Math.min(task.progress, 99)} size="small" status="active" />}
                  <div className="task-item-actions">
                    <Button size="small" type={ready ? "default" : "primary"} onClick={() => handleTaskAction(task)}>
                      {ready ? "查看详情" : failed ? "查看/重试" : "恢复跟踪"}
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <p className="muted-empty">暂无最近的处理任务</p>
        )}
      </Drawer>
      <Modal title="使用指南" open={help} onCancel={() => setHelp(false)} footer={null} centered>
        <div className="guide">
          <h3>01　登录工作台</h3>
          <p>使用账号密码或访问令牌登录。仅有问答权限的令牌可以直接输入会议名称或编号提问。</p>
          <h3>02　录音或上传资料</h3>
          <p>
            为每场会议填写名称。同名资料会更新原会议。录音需允许麦克风权限。录音时关闭弹窗会继续录音，点击“查看录音”即可结束。提交后可在后台处理，进度中断时可重连。
          </p>
          <h3>03　检索会议内容</h3>
          <p>
            在会议库点击名称查看纪要和原文。也可以在 AI
            问答中留空查询全部授权会议。提问时，问题和相关资料可能发送到配置的模型服务。点击答案中的数字可查看原文，有录音时可跳到对应时间。
          </p>
        </div>
      </Modal>
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <ConfigProvider
    locale={zhCN}
    button={{ autoInsertSpace: false }}
    theme={{
      token: {
        colorPrimary: "#6649ed",
        colorText: "#202238",
        colorTextPlaceholder: "#86899f",
        colorBorder: "#dedfeb",
        borderRadius: 10,
        controlHeight: 40,
        fontFamily: 'Inter, "PingFang SC", "Microsoft YaHei", sans-serif',
      },
    }}
  >
    <App />
  </ConfigProvider>,
);
