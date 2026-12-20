import { useEffect, useState } from "react";
import { Button, Checkbox, Input, Modal, Popconfirm, Select, Spin, Tag, message } from "antd";
import {
  CheckSquareOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import { titleOf } from "./display";
import type { ActionItem, Workspace } from "./useWorkspace";

const STATUS_META: Record<string, { label: string; color: string }> = {
  pending: { label: "待办", color: "gold" },
  in_progress: { label: "进行中", color: "blue" },
  done: { label: "已完成", color: "green" },
};

export function ActionCenter({ w, view }: { w: Workspace; view: (id: string) => void }) {
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [search, setSearch] = useState("");
  const [meetingFilter, setMeetingFilter] = useState("");
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ActionItem | null>(null);
  const [title, setTitle] = useState("");
  const [owner, setOwner] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [status, setStatus] = useState("pending");
  const [meetingId, setMeetingId] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (w.access && !w.scoped) void w.loadActions();
  }, [w.access, w.scoped]);

  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  const filtered = w.actions.filter((item) => {
    if (statusFilter && item.status !== statusFilter) return false;
    if (meetingFilter && item.meeting_id !== meetingFilter) return false;
    const kw = search.trim().toLowerCase();
    if (
      kw &&
      !`${item.title} ${item.owner} ${item.meeting_id}`.toLowerCase().includes(kw)
    )
      return false;
    return true;
  });

  const stats = {
    pending: w.actions.filter((a) => a.status === "pending").length,
    in_progress: w.actions.filter((a) => a.status === "in_progress").length,
    done: w.actions.filter((a) => a.status === "done").length,
    overdue: w.actions.filter((a) => a.status !== "done" && a.due_date && a.due_date < today).length,
  };

  function openCreate() {
    setEditing(null);
    setTitle("");
    setOwner("");
    setDueDate("");
    setStatus("pending");
    setMeetingId("");
    setModalOpen(true);
  }

  function openEdit(item: ActionItem) {
    setEditing(item);
    setTitle(item.title);
    setOwner(item.owner);
    setDueDate(item.due_date);
    setStatus(item.status);
    setMeetingId(item.meeting_id);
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
        });
        void message.success("待办已更新");
      } else {
        await w.createAction({
          meeting_id: meetingId,
          title: title.trim(),
          owner: owner.trim(),
          due_date: dueDate,
          status,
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
          <b>{w.actions.length}</b>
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
                      <button className="link" onClick={() => view(item.meeting_id)}>
                        {meetingName}
                      </button>
                    )}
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
        </div>
      </Modal>
    </section>
  );
}
