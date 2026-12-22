import { useEffect, useState } from "react";
import { Button, Checkbox, Input, Modal, Popconfirm, Progress, Select, Spin, Tag, message } from "antd";
import {
  CheckSquareOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import { titleOf } from "./display";
import type { ActionItem, ActionProgress, AudioLocation, Workspace } from "./useWorkspace";

const STATUS_META: Record<string, { label: string; color: string }> = {
  pending: { label: "待办", color: "gold" },
  in_progress: { label: "进行中", color: "blue" },
  done: { label: "已完成", color: "green" },
};

export function ActionCenter({ w, view }: { w: Workspace; view: (id: string, audio?: AudioLocation) => void }) {
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [search, setSearch] = useState("");
  const [meetingFilter, setMeetingFilter] = useState("");
  const [ownerFilter, setOwnerFilter] = useState("");
  const [groupFilter, setGroupFilter] = useState("");
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ActionItem | null>(null);
  const [title, setTitle] = useState("");
  const [owner, setOwner] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [status, setStatus] = useState("pending");
  const [meetingId, setMeetingId] = useState("");
  const [saving, setSaving] = useState(false);
  const [relatedId, setRelatedId] = useState("");
  const [progressNote, setProgressNote] = useState("");
  const [progress, setProgress] = useState<ActionProgress | null>(null);
  const [progressOpen, setProgressOpen] = useState(false);
  const [progressLoading, setProgressLoading] = useState(false);

  useEffect(() => {
    if (w.access && !w.scoped) void w.loadActions();
  }, [w.access, w.scoped]);

  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  const filtered = w.actions.filter((item) => {
    if (statusFilter && item.status !== statusFilter) return false;
    if (meetingFilter && item.meeting_id !== meetingFilter) return false;
    if (ownerFilter && item.owner !== ownerFilter) return false;
    if (groupFilter && item.group_id !== groupFilter) return false;
    const kw = search.trim().toLowerCase();
    if (
      kw &&
      !`${item.title} ${item.owner} ${item.meeting_id}`.toLowerCase().includes(kw)
    )
      return false;
    return true;
  });

  const stats = w.actionSummary?.totals || {
    total: w.actions.length,
    pending: w.actions.filter((a) => a.status === "pending").length,
    in_progress: w.actions.filter((a) => a.status === "in_progress").length,
    done: w.actions.filter((a) => a.status === "done").length,
    overdue: w.actions.filter((a) => a.status !== "done" && a.due_date && a.due_date < today).length,
  };
  const groupList = w.actionSummary?.linked_groups || [];
  const meetingName = (id: string) => titleOf(w.allMeetings.find(m => m.meeting_id === id)?.meeting_name || id || "未关联会议");
  function openSource(item: ActionItem) {
    if (item.source_task_id && item.source_segments.length) {
      view(item.meeting_id, { taskId: item.source_task_id, segmentIndex: item.source_segments[0] });
    } else if (item.meeting_id) {
      view(item.meeting_id);
    }
  }
  async function showProgress(itemId: string) {
    setProgressOpen(true);
    setProgressLoading(true);
    setProgress(null);
    try { setProgress(await w.getActionProgress(itemId)); }
    catch { void message.error("暂时无法获取进展"); }
    finally { setProgressLoading(false); }
  }

  function openCreate() {
    setEditing(null);
    setTitle("");
    setOwner("");
    setDueDate("");
    setStatus("pending");
    setMeetingId("");
    setRelatedId("");
    setProgressNote("");
    setModalOpen(true);
  }

  function openEdit(item: ActionItem) {
    setEditing(item);
    setTitle(item.title);
    setOwner(item.owner);
    setDueDate(item.due_date);
    setStatus(item.status);
    setMeetingId(item.meeting_id);
    setRelatedId("");
    setProgressNote("");
    setModalOpen(true);
  }

  async function save() {
    if (!title.trim() || saving) return;
    setSaving(true);
    try {
      if (editing) {
        await w.updateAction(editing.item_id, {
          title: title.trim(),
          owner: owner.trim(),
          due_date: dueDate,
          status,
          related_item_id: relatedId || undefined,
          progress_note: progressNote.trim() || undefined,
        });
        void message.success("待办已更新");
      } else {
        await w.createAction({
          meeting_id: meetingId,
          title: title.trim(),
          owner: owner.trim(),
          due_date: dueDate,
          status,
          related_item_id: relatedId || undefined,
        });
        void message.success("已新建待办");
      }
      setModalOpen(false);
    } catch (e) {
      void message.error(e instanceof Error ? e.message : "保存失败");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="panel action-center">
      <div className="panel-head">
        <h2>
          <span className="badge folder">
            <CheckSquareOutlined />
          </span>
          待办中心
        </h2>
        <div className="head-tools">
          <Button icon={<ReloadOutlined />} loading={w.loadingActions} onClick={() => void w.loadActions()}>
            刷新
          </Button>
          {!w.scoped && (
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
              新建待办
            </Button>
          )}
        </div>
      </div>

      <div className="kpi-strip">
        <button className={!statusFilter ? "kpi active" : "kpi"} onClick={() => setStatusFilter("")}>
          <b>{stats.total}</b>
          <span>全部</span>
        </button>
        <button className={statusFilter === "pending" ? "kpi active" : "kpi"} onClick={() => setStatusFilter("pending")}>
          <b>{stats.pending}</b>
          <span>待办</span>
        </button>
        <button className={statusFilter === "in_progress" ? "kpi active" : "kpi"} onClick={() => setStatusFilter("in_progress")}>
          <b>{stats.in_progress}</b>
          <span>进行中</span>
        </button>
        <button className={statusFilter === "done" ? "kpi active" : "kpi"} onClick={() => setStatusFilter("done")}>
          <b>{stats.done}</b>
          <span>已完成</span>
        </button>
        <div className="kpi warn">
          <b>{stats.overdue}</b>
          <span>已逾期</span>
        </div>
      </div>

      <div className="panel cross-action-summary">
        <h3>跨会议进展</h3>
        <Progress percent={stats.total ? Math.round(stats.done / stats.total * 100) : 0} />
        <p>已完成 {stats.done} / {stats.total} 项，进行中 {stats.in_progress} 项，逾期 {stats.overdue} 项。</p>
        {groupList.length > 0 && <div className="stack">
          {groupList.slice(0, 6).map(group => (
            <button className="link" key={group.group_id} onClick={() => setGroupFilter(group.group_id)}>
              {group.title} · {group.meeting_ids.length} 场会议 · 完成 {group.done}/{group.total}
              {group.overdue ? ` · 逾期 ${group.overdue}` : ""}
            </button>
          ))}
          {groupList.length > 6 && <Select allowClear showSearch optionFilterProp="label" placeholder="查看其他关联事项"
            value={groupFilter || undefined} onChange={value => setGroupFilter(value || "")}
            options={groupList.map(group => ({value: group.group_id, label: `${group.title} · 完成 ${group.done}/${group.total}`}))} />}
          {groupFilter && <Button size="small" onClick={() => setGroupFilter("")}>查看全部待办</Button>}
        </div>}
      </div>

      <div className="filter-bar">
        <Input
          prefix={<SearchOutlined />}
          aria-label="搜索待办"
          placeholder="搜索事项、负责人或会议"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          allowClear
        />
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          placeholder="全部来源会议"
          value={meetingFilter || undefined}
          onChange={(val) => setMeetingFilter(val || "")}
          options={(w.allMeetings.length ? w.allMeetings : w.meetings).map((m) => ({
            label: titleOf(m.meeting_name || m.meeting_id),
            value: m.meeting_id,
          }))}
        />
        <Select allowClear showSearch optionFilterProp="label" placeholder="全部负责人"
          value={ownerFilter || undefined} onChange={v => setOwnerFilter(v || "")}
          options={(w.actionSummary?.owners || []).filter(row => row.owner).map(row => ({
            value: row.owner, label: `${row.owner}（${row.done}/${row.total}）`
          }))} />
      </div>

      {w.loadingActions && !w.actions.length ? (
        <div className="center">
          <Spin />
        </div>
      ) : filtered.length ? (
        <div className="action-list">
          {filtered.map((item) => {
            const overdue = item.status !== "done" && item.due_date && item.due_date < today;
            const meta = STATUS_META[item.status] || STATUS_META.pending;
            const meetingName = item.meeting_id
              ? titleOf(
                  (w.allMeetings.find((m) => m.meeting_id === item.meeting_id) ||
                    w.meetings.find((m) => m.meeting_id === item.meeting_id))
                    ?.meeting_name || item.meeting_id,
                )
              : "";
            return (
              <div key={item.item_id} className={item.status === "done" ? "action-row is-done" : "action-row"}>
                <Checkbox
                  checked={item.status === "done"}
                  aria-label={`标记完成 ${item.title}`}
                  onChange={() =>
                    void w.updateAction(item.item_id, {
                      status: item.status === "done" ? "pending" : "done",
                    })
                  }
                />
                <div className="action-body">
                  <div className="action-title">{item.title}</div>
                  <div className="action-meta">
                    <Tag color={meta.color}>{meta.label}</Tag>
                    {item.owner && <Tag>{item.owner}</Tag>}
                    {item.due_date && (
                      <Tag color={overdue ? "red" : "default"}>
                        {overdue ? "逾期 " : "截止 "}
                        {item.due_date}
                      </Tag>
                    )}
                    {meetingName && (
                      <button className="link" onClick={() => openSource(item)}>
                        {meetingName}{item.source_task_id && item.source_segments.length ? " · 原文" : ""}
                      </button>
                    )}
                    <Button size="small" type="link" onClick={() => void showProgress(item.item_id)}>进展记录</Button>
                  </div>
                </div>
                {!w.scoped && (
                  <div className="row-actions">
                    <button className="icon-act" aria-label="编辑待办" onClick={() => openEdit(item)}>
                      <EditOutlined />
                    </button>
                    <Popconfirm
                      title="确定删除这条待办吗？"
                      okText="删除"
                      cancelText="取消"
                      okButtonProps={{ danger: true }}
                      onConfirm={() => void w.deleteAction(item.item_id)}
                    >
                      <button className="icon-act danger" aria-label="删除待办">
                        <DeleteOutlined />
                      </button>
                    </Popconfirm>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <div className="center">
          <b>{w.actions.length ? "没有符合筛选条件的待办" : "暂无待办事项"}</b>
          <p>可以在会议详情页从纪要一键导入待办，或点击右上角“新建待办”。</p>
        </div>
      )}

      <Modal
        title={editing ? "编辑待办" : "新建待办"}
        open={modalOpen}
        onCancel={() => !saving && setModalOpen(false)}
        onOk={() => void save()}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        okButtonProps={{ disabled: !title.trim() }}
        centered
      >
        <div className="stack">
          <label>
            待办内容
            <Input.TextArea
              rows={3}
              maxLength={500}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：市场部在下周五前提交顾客满意度调查报告"
            />
          </label>
          <div className="two-col">
            <label>
              负责人
              <Input maxLength={120} value={owner} onChange={(e) => setOwner(e.target.value)} placeholder="如：市场部 / 张三" />
            </label>
            <label>
              状态
              <Select
                value={status}
                onChange={setStatus}
                options={[
                  { value: "pending", label: "待办" },
                  { value: "in_progress", label: "进行中" },
                  { value: "done", label: "已完成" },
                ]}
              />
            </label>
          </div>
          <div className="two-col">
            <label>
              截止日期
              <input
                type="date"
                className="date-input"
                aria-label="截止日期"
                value={dueDate}
                onChange={(e) => setDueDate(e.target.value)}
              />
            </label>
            {!editing && (
              <label>
                关联会议（可选）
                <Select
                  allowClear
                  showSearch
                  optionFilterProp="label"
                  value={meetingId || undefined}
                  onChange={(v) => setMeetingId(v || "")}
                  placeholder="选择来源会议"
                  options={w.meetings.map((m) => ({
                    label: titleOf(m.meeting_name || m.meeting_id),
                    value: m.meeting_id,
                  }))}
                />
              </label>
            )}
          </div>
          <label>
            关联其他会议的待办（可选）
            <Select allowClear showSearch optionFilterProp="label" placeholder="选择同一事项的后续任务"
              value={relatedId || undefined} onChange={v => setRelatedId(v || "")}
              options={w.actions.filter(a => a.item_id !== editing?.item_id && a.meeting_id !== meetingId && a.group_id !== editing?.group_id)
                .map(a => ({value:a.item_id,label:`${meetingName(a.meeting_id)} · ${a.title}`}))} />
          </label>
          {editing && <label>
            本次进展说明（可选）
            <Input.TextArea rows={2} maxLength={1000} value={progressNote}
              onChange={e => setProgressNote(e.target.value)} placeholder="记录已完成工作、阻塞或下一步安排" />
          </label>}
        </div>
      </Modal>
      <Modal title="待办进展记录" open={progressOpen} onCancel={() => setProgressOpen(false)} footer={null}>
        {progressLoading ? <Spin /> : progress && <div className="stack">
          {progress.counts && <div>
            <Progress percent={Math.round(progress.counts.done / Math.max(1, progress.counts.total) * 100)} />
            <small>已完成 {progress.counts.done} 项 · 进行中 {progress.counts.in_progress} 项 · 待办 {progress.counts.pending} 项</small>
          </div>}
          {progress.items.map(item => <div key={item.item_id}>
            <Tag color={STATUS_META[item.status]?.color}>{STATUS_META[item.status]?.label}</Tag>
            {item.title}
            {(item.owner || item.due_date) && <div><small>{item.owner ? `负责人 ${item.owner}` : ""}{item.due_date ? ` · 截止 ${item.due_date}` : ""}</small></div>}
            {item.meeting_id && <Button type="link" onClick={() => { setProgressOpen(false); openSource(item); }}>
              {meetingName(item.meeting_id)}{item.source_task_id ? " · 原文" : ""}
            </Button>}
            {progress.items.length > 1 && <Popconfirm title="解除此事项的关联？" description="这条待办及其进展仍会保留。"
              okText="解除关联" cancelText="取消" onConfirm={async () => {
                try { await w.updateAction(item.item_id, { unlink: true }); setProgressOpen(false); }
                catch { void message.error("解除关联失败，请重试"); }
              }}><Button type="link" size="small">解除关联</Button></Popconfirm>}
          </div>)}
          {progress.events.length ? progress.events.map(event => <div key={event.event_id} className="action-row">
            <div className="action-body">
              <small>{new Date(event.created_at * 1000).toLocaleString("zh-CN")} · {STATUS_META[event.status]?.label}{event.details?.actor && ` · ${event.details.actor}`}</small>
              <div>{event.details?.after?.title || progress.items.find(a => a.item_id === event.item_id)?.title}</div>
              {event.details?.before && event.details.after && <small>
                {event.details.before.status !== event.details.after.status && `${STATUS_META[event.details.before.status]?.label} → ${STATUS_META[event.details.after.status]?.label} `}
                {event.details.before.owner !== event.details.after.owner && `负责人 ${event.details.before.owner || "未指定"} → ${event.details.after.owner || "未指定"} `}
                {event.details.before.due_date !== event.details.after.due_date && `截止 ${event.details.before.due_date || "未设置"} → ${event.details.after.due_date || "未设置"}`}
              </small>}
              <p>{event.note || ({created:"新建事项",imported:"从会议纪要导入",linked:"关联其他会议待办",unlinked:"解除会议待办关联",updated:"更新事项"})[event.change_kind] || "更新进展"}</p>
            </div>
          </div>) : <p>暂无进展记录，已有旧待办可继续更新。</p>}
        </div>}
      </Modal>
    </section>
  );
}
