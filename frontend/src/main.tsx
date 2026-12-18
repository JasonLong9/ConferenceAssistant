import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Alert, Avatar, Button, ConfigProvider, Dropdown, Input, Modal, Select, Spin, Tooltip } from "antd";
import zhCN from "antd/locale/zh_CN";
import {
  AppstoreOutlined,
  ArrowRightOutlined,
  ArrowUpOutlined,
  AudioOutlined,
  CalendarOutlined,
  CheckSquareOutlined,
  CloudUploadOutlined,
  DownOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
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
import { useWorkspace, type AudioLocation, type Workspace } from "./useWorkspace";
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

function Meetings({
  w,
  full,
  change,
  open,
  view,
}: {
  w: Workspace;
  full: boolean;
  change: (page: Page) => void;
  open: (id: string) => void;
  view: (id: string) => void;
}) {
  const [search, setSearch] = useState("");
  const list = full
    ? w.meetings.filter((m) =>
        (titleOf(m.meeting_name || m.meeting_id) + " " + m.meeting_id)
          .toLowerCase()
          .includes(search.trim().toLowerCase()),
      )
    : w.meetings.slice(0, 5);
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
            加载会议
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
          placeholder="搜索已加载的会议"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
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
                  <b>{titleOf(m.meeting_name || m.meeting_id)}</b>
                  <small>查看会议详情</small>
                </span>
              </button>
              <button className="open-chat" onClick={() => open(m.meeting_id)}>
                <MessageOutlined /> 提问
              </button>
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
  const showResponse = full && w.askedMeeting === w.meeting.trim() && (w.asking || answer);
  return (
    <section className="panel assistant">
      <div className="panel-head">
        <h2>
          <span className="badge ai">
            <Spark />
          </span>
          AI 会议问答
        </h2>
        {w.scoped ? null : (
          <button className="link" onClick={() => setById(!byId)}>
            {byId ? <FolderOpenOutlined /> : <EditOutlined />}
            {byId ? "选择会议" : "输入会议名称"}
          </button>
        )}
      </div>
      {manual ? (
        <Input
          aria-label="查询会议名称或编号"
          allowClear
          placeholder="输入会议名称或编号，留空查询全部会议"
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
        <div className="conversation" aria-live="polite">
          <div className="query">
            <small>
              {w.askedMeeting
                ? titleOf(
                    w.meetings.find((m) => m.meeting_id === w.askedMeeting)?.meeting_name || w.askedMeeting,
                  )
                : "全部授权会议"}
            </small>
            {w.answerQuestion}
          </div>
          {w.asking ? (
            <div className="thinking">
              <Spin size="small" /> 正在检索会议资料…
            </div>
          ) : (
            answer && (
              <>
                {answer.status === "answered" && (
                  <ResponseText answer={answer} meeting={w.askedMeeting} openAudio={w.scoped ? undefined : view} />
                )}
                {answer.status === "abstained" && (
                  <Alert showIcon type="info" message="会议资料不足以回答该问题。" />
                )}
                {answer.status === "error" && (
                  <Alert
                    showIcon
                    type="warning"
                    message="AI 暂时无法回答，请稍后再试。"
                    action={
                      w.askedMeeting && !w.scoped ? (
                        <Button size="small" onClick={() => view(w.askedMeeting)}>
                          查看原文
                        </Button>
                      ) : null
                    }
                  />
                )}
              </>
            )
          )}
        </div>
      ) : (
        <div className="suggestions">
          <small>试试这样问</small>
          {suggestions.map(({ text, icon }) => (
            <button
              key={text}
              onClick={() => {
                w.setQuestion(text);
                input.current?.focus();
              }}
            >
              {icon}
              {text}
              <ArrowRightOutlined />
            </button>
          ))}
        </div>
      )}
      <div className="composer">
        <Input.TextArea
          ref={input}
          aria-label="问题"
          autoSize={{ minRows: 2, maxRows: 6 }}
          variant="borderless"
          value={w.question}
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
          <small>Enter 发送 · Shift + Enter 换行</small>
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
  const [capture, setCapture] = useState<CaptureMode | null>(null);
  const [lastMode, setLastMode] = useState<CaptureMode>("上传");
  const [pending, setPending] = useState<CaptureMode | null>(null);
  const [detail, setDetail] = useState("");
  const [audioLocation, setAudioLocation] = useState<AudioLocation>();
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
  const view = (id: string, audio?: AudioLocation) => {
    setDetail(id);
    setAudioLocation(audio);
    setCapture(null);
    setPage("会议库");
    window.scrollTo(0, 0);
  };
  const inFlight = w.processing || (!!w.taskId && !w.progress?.done);
  const actions = (
    <div className="actions">
      {inFlight ? (
        <Button
          type="primary"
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
          <Button type="primary" icon={<AudioOutlined />} onClick={() => launch("录音")}>
            开始录音
          </Button>
          <Button icon={<CloudUploadOutlined />} onClick={() => launch("上传")}>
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
              <Button type="primary" icon={<UserOutlined />} onClick={() => w.setAuthOpen(true)}>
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
              </>
            ) : (
              page
            )}
            {actions}
          </div>
        )}
        {w.error && <Alert type="error" showIcon closable onClose={() => w.setError("")} message={w.error} />}
        {!capture && !detail && w.taskId && w.progress?.done && (
          <Alert
            showIcon
            type={w.progress.index_status === "ready" ? "success" : "error"}
            message={w.progress.index_status === "ready" ? "会议已整理完成" : w.progress.index_status === "failed" ? "原文与纪要已保存，会议入库失败" : "会议处理失败"}
            action={w.progress.index_status === "failed" && <Button loading={w.processing} onClick={w.retryIndex}>重新入库</Button>}
            closable
          />
        )}
        {detail && w.access ? (
          <MeetingDetail key={detail} w={w} id={detail} audioLocation={audioLocation} ask={() => open(detail)} />
        ) : (
          <div className="panels">
            {page !== "AI 问答" && <Meetings w={w} full={!home} change={change} open={open} view={view} />}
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
      <Modal title="使用指南" open={help} onCancel={() => setHelp(false)} footer={null} centered>
        <div className="guide">
          <h3>01　登录工作台</h3>
          <p>使用账号密码或访问令牌登录。仅有问答权限的令牌可以直接输入会议名称或编号提问。</p>
          <h3>02　录音或上传资料</h3>
          <p>
            为每场会议填写名称。同名资料会更新原会议。录音需允许麦克风权限，结束后自动处理。处理期间请勿刷新页面，若进度中断可重连。
          </p>
          <h3>03　检索会议内容</h3>
          <p>
            在会议库点击名称查看纪要和原文。也可以在 AI
            问答中留空查询全部授权会议。提交问题时，问题和相关资料可能发送到配置的模型服务。展开回答下方的资料可查看原文。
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
