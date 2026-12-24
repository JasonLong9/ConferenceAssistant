import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Empty, Input, Modal, Popconfirm, Select, Space, Tag, Timeline, Typography, message } from "antd";
import { BranchesOutlined, ImportOutlined, LinkOutlined, PlusOutlined, ReloadOutlined, ThunderboltOutlined, WarningOutlined } from "@ant-design/icons";
import type { AudioLocation, Meeting, Workspace } from "./useWorkspace";

type Project = {
  project_id: string;
  name: string;
  description: string;
  active_decisions: number;
  meetings_count: number;
};

type Decision = {
  decision_id: string;
  project_id: string;
  meeting_id: string;
  source_task_id: string;
  topic_key: string;
  title: string;
  summary: string;
  status: string;
  owner: string;
  decided_at: string;
  source_segments: number[];
  manual: boolean;
  supersedes_count?: number;
};

type Relation = {
  effective?: boolean;
  relation_id: string;
  from_type: string;
  from_id: string;
  relation_type: string;
  to_type: string;
  to_id: string;
  reason: string;
  evidence_meeting_id: string;
  evidence_task_id: string;
  confidence: number;
};

type StalledAction = {
  group_id: string;
  title: string;
  owner: string;
  meeting_count: number;
  meetings: { meeting_id: string; meeting_date: string }[];
};

const STATUS_TAG: Record<string, { label: string; color: string }> = {
  active: { label: "当前有效", color: "green" },
  superseded: { label: "已被替代", color: "default" },
  proposed: { label: "讨论/提议", color: "gold" },
  rejected: { label: "已否决", color: "red" },
  completed: { label: "已完成", color: "blue" },
};

const REL_LABEL: Record<string, string> = {
  supersedes: "替代了",
  proposes_change: "提议修改",
  rejects: "否决",
  spawns_action: "产生待办",
  completed_in: "完成于",
  owned_by: "负责",
};

export function DecisionTracker({ w, view }: { w: Workspace; view: (id: string, audio?: AudioLocation) => void }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState<string>("");
  const [decisions, setDecisions] = useState<Decision[]>([]);
  const [relations, setRelations] = useState<Relation[]>([]);
  const [stalled, setStalled] = useState<StalledAction[]>([]);
  const [loading, setLoading] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [tlOpen, setTlOpen] = useState(false);
  const [tlData, setTlData] = useState<{ root_decision_id: string; decisions: Decision[]; relations: Relation[] } | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importMeetingId, setImportMeetingId] = useState("");
  const [importDate, setImportDate] = useState("");
  const [importing, setImporting] = useState(false);
  const [importSearch, setImportSearch] = useState("");
  const [importMeetings, setImportMeetings] = useState<Meeting[]>([]);
  const [importKnownMeetings, setImportKnownMeetings] = useState<Record<string, Meeting>>({});
  const [importNextCursor, setImportNextCursor] = useState<string | null>(null);
  const [importLoading, setImportLoading] = useState(false);
  const [importError, setImportError] = useState("");
  const importReqRef = useRef<AbortController | null>(null);
  const [relOpen, setRelOpen] = useState(false);
  const [relFrom, setRelFrom] = useState("");
  const [relType, setRelType] = useState("supersedes");
  const [relTo, setRelTo] = useState("");
  const [relReason, setRelReason] = useState("");

  const loadProjects = useCallback(async () => {
    if (!w.access || w.scoped) return;
    try {
      const r = await w.request("/api/decisions/projects");
      if (!r.ok) return;
      const data = await r.json();
      const list: Project[] = data.projects || [];
      setProjects(list);
      if (!projectId && list.length) setProjectId(list[0].project_id);
    } catch {
      // Ignore transient errors
    }
  }, [w.access, w.scoped, w.request, projectId]);

  const loadBoard = useCallback(async (pid: string) => {
    if (!w.access || w.scoped || !pid) {
      setDecisions([]);
      setRelations([]);
      setStalled([]);
      return;
    }
    setLoading(true);
    try {
      const [dr, sr] = await Promise.all([
        w.request(`/api/decisions?project_id=${encodeURIComponent(pid)}`),
        w.request(`/api/decisions/stalled-actions?project_id=${encodeURIComponent(pid)}&min_meetings=3`),
      ]);
      if (dr.ok) {
        const d = await dr.json();
        setDecisions(d.decisions || []);
        setRelations(d.relations || []);
      }
      if (sr.ok) {
        const s = await sr.json();
        setStalled(s.items || []);
      }
    } finally {
      setLoading(false);
    }
  }, [w.access, w.scoped, w.request]);

  useEffect(() => {
    void loadProjects();
  }, [loadProjects]);

  useEffect(() => {
    if (projectId) void loadBoard(projectId);
  }, [projectId, loadBoard]);

  async function createProject() {
    if (!newName.trim()) return;
    const r = await w.request("/api/decisions/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: newName.trim(), description: newDesc.trim() }),
    });
    if (!r.ok) {
      void message.error("创建项目失败");
      return;
    }
    const created: Project = await r.json();
    setCreateOpen(false);
    setNewName("");
    setNewDesc("");
    await loadProjects();
    setProjectId(created.project_id);
    void message.success("已创建决策项目");
  }

  async function analyzeEvolution() {
    if (!projectId || analyzing) return;
    setAnalyzing(true);
    try {
      const r = await w.request(`/api/decisions/projects/${encodeURIComponent(projectId)}/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ apply: true }),
      });
      if (!r.ok) {
        void message.error("演变分析失败，请稍后重试");
        return;
      }
      const data = await r.json();
      void message.success(`已识别并写入 ${(data.applied || []).length} 条演变关系`);
      await loadBoard(projectId);
    } finally {
      setAnalyzing(false);
    }
  }

  async function openTimeline(decisionId: string) {
    const r = await w.request(`/api/decisions/${encodeURIComponent(decisionId)}/timeline`);
    if (!r.ok) {
      void message.error("无法获取演变时间线");
      return;
    }
    setTlData(await r.json());
    setTlOpen(true);
  }

  async function removeRelation(relationId: string) {
    const r = await w.request(`/api/decisions/relations/${encodeURIComponent(relationId)}`, { method: "DELETE" });
    if (!r.ok) {
      void message.error("撤销关系失败，请稍后重试");
      return;
    }
    void message.success("关系已撤销，决定状态已更新");
    await loadBoard(projectId);
    await loadProjects();
    if (tlData) await openTimeline(tlData.root_decision_id);
  }

  const loadImportMeetings = useCallback(async (cursor?: string, query = importSearch) => {
    if (!w.access || w.scoped) return;
    importReqRef.current?.abort();
    const controller = new AbortController();
    importReqRef.current = controller;
    const params = new URLSearchParams({ limit: "50" });
    if (cursor) params.set("cursor", cursor);
    if (query.trim()) params.set("q", query.trim());
    setImportLoading(true);
    setImportError("");
    try {
      const r = await w.request(`/api/agent/meetings/page?${params}`, { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (!r.ok) {
        setImportError(r.status === 403 ? "当前账号无权浏览会议列表" : "加载会议列表失败，请重试");
        if (!cursor) {
          setImportMeetings([]);
          setImportNextCursor(null);
        }
        return;
      }
      const data = await r.json();
      if (controller.signal.aborted) return;
      const rows: Meeting[] = Array.isArray(data.meetings) ? data.meetings : [];
      setImportMeetings((prev) => {
        if (!cursor) return rows;
        const seen = new Set(prev.map((m) => m.meeting_id));
        return [...prev, ...rows.filter((m) => !seen.has(m.meeting_id))];
      });
      setImportKnownMeetings((prev) => {
        const next = { ...prev };
        for (const row of rows) next[row.meeting_id] = row;
        return next;
      });
      setImportNextCursor(typeof data.next_cursor === "string" ? data.next_cursor : null);
    } catch (err) {
      if (!controller.signal.aborted && (err as Error)?.name !== "AbortError") {
        setImportError("无法连接服务加载会议列表，请重试");
      }
    } finally {
      if (importReqRef.current === controller) setImportLoading(false);
    }
  }, [w.access, w.scoped, w.request, importSearch]);

  useEffect(() => {
    if (!importOpen || !w.access || w.scoped) return;
    const timer = window.setTimeout(() => void loadImportMeetings(undefined, importSearch), importSearch ? 220 : 0);
    return () => {
      window.clearTimeout(timer);
      importReqRef.current?.abort();
    };
  }, [importOpen, importSearch, w.access, w.scoped, loadImportMeetings]);

  async function importFromMeeting() {
    if (!projectId || !importMeetingId || importing) return;
    setImporting(true);
    try {
      const tr = await w.request(`/api/process/tasks?meeting_id=${encodeURIComponent(importMeetingId)}&status=succeeded&limit=1`);
      if (!tr.ok) {
        void message.error(tr.status === 403 ? "无权读取该会议的处理版本" : "无法读取会议处理版本");
        return;
      }
      const td = await tr.json();
      const latest = (td.tasks || [])[0];
      if (!latest?.task_id) {
        void message.error("该会议暂无已完成的处理版本");
        return;
      }
      const r = await w.request(`/api/decisions/import/${encodeURIComponent(latest.task_id)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_id: projectId, meeting_date: importDate.trim() }),
      });
      if (!r.ok) {
        const result = await r.json().catch(() => ({}));
        const detail = typeof result.detail === "string" && /[\u4e00-\u9fff]/.test(result.detail) ? result.detail : "";
        void message.error(detail || (r.status === 403 ? "无权导入该会议决定" : "导入失败，请检查日期格式（YYYY-MM-DD）"));
        return;
      }
      const data = await r.json();
      const addedCount = (data.added || []).length;
      const skippedCount = data.skipped || 0;
      if (addedCount === 0 && skippedCount > 0) {
        void message.info(`没有新增决定，已跳过 ${skippedCount} 条重复记录`);
      } else if (addedCount === 0) {
        void message.info("该会议纪要中暂无可导入的决定");
      } else {
        void message.success(`新增 ${addedCount} 条决定，跳过 ${skippedCount} 条重复`);
      }
      setImportOpen(false);
      setImportMeetingId("");
      setImportDate("");
      setImportSearch("");
      await loadBoard(projectId);
      await loadProjects();
    } catch {
      void message.error("网络异常，导入决定失败，请重试");
    } finally {
      setImporting(false);
    }
  }

  async function createRelation() {
    if (!relFrom || !relTo || relFrom === relTo) {
      void message.warning("请选择两条不同的决定");
      return;
    }
    const r = await w.request("/api/decisions/relations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        from_type: "decision",
        from_id: relFrom,
        relation_type: relType,
        to_type: "decision",
        to_id: relTo,
        reason: relReason.trim(),
      }),
    });
    if (!r.ok) {
      const result = await r.json().catch(() => ({}));
      void message.error(typeof result.detail === "string" && /[\u4e00-\u9fff]/.test(result.detail)
        ? result.detail : "添加关系失败，请核对两条决定的状态和日期");
      return;
    }
    void message.success("已添加演变关系");
    setRelOpen(false);
    setRelFrom("");
    setRelTo("");
    setRelReason("");
    await loadBoard(projectId);
    await loadProjects();
  }

  const active = decisions.filter((d) => d.status === "active");
  const others = decisions.filter((d) => d.status !== "active");
  const importOptions = (() => {
    const map = new Map<string, Meeting>();
    for (const row of importMeetings) map.set(row.meeting_id, row);
    return [...map.values()].map((m) => ({
      value: m.meeting_id,
      label: m.meeting_name || m.meeting_id,
    }));
  })();

  return (
    <div style={{ padding: "16px 0", display: "flex", flexDirection: "column", gap: 16 }}>
      <Space wrap style={{ justifyContent: "space-between", width: "100%" }}>
        <Space wrap>
          <BranchesOutlined style={{ fontSize: 18 }} />
          <Typography.Title level={4} style={{ margin: 0 }}>决策演变追踪</Typography.Title>
          <Select
            placeholder="选择项目"
            style={{ minWidth: 240 }}
            value={projectId || undefined}
            onChange={(v) => setProjectId(v)}
            options={projects.map((p) => ({
              value: p.project_id,
              label: `${p.name}（有效 ${p.active_decisions} / 会议 ${p.meetings_count}）`,
            }))}
          />
        </Space>
        <Space wrap>
          <Button icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>新建项目</Button>
          <Button icon={<ImportOutlined />} onClick={() => setImportOpen(true)} disabled={!projectId}>导入决定</Button>
          <Button icon={<LinkOutlined />} onClick={() => setRelOpen(true)} disabled={decisions.length < 2}>添加关系</Button>
          <Button icon={<ReloadOutlined />} onClick={() => void loadBoard(projectId)} disabled={!projectId}>刷新</Button>
          <Button type="primary" icon={<ThunderboltOutlined />} loading={analyzing} onClick={() => void analyzeEvolution()} disabled={decisions.length < 2}>
            AI 识别演变关系
          </Button>
        </Space>
      </Space>

      {stalled.length > 0 && (
        <Alert
          type="warning"
          showIcon
          icon={<WarningOutlined />}
          message={`发现 ${stalled.length} 项连续 3 次及以上会议未完成的滞留待办`}
          description={
            <Space direction="vertical" size={4}>
              {stalled.map((s) => (
                <div key={s.group_id}>
                  <Tag color="orange">跨 {s.meeting_count} 场</Tag>
                  <strong>{s.title}</strong>{s.owner ? ` · ${s.owner}` : ""}
                </div>
              ))}
            </Space>
          }
        />
      )}

      {!projectId ? (
        <Empty description="请先新建或选择一个项目，绑定会议日期后导入决定追踪演变。" />
      ) : (
        <>
          <Card title={`当前有效决定（${active.length}）`} loading={loading}>
            {active.length === 0 ? (
              <Empty description="暂无当前有效决定" image={Empty.PRESENTED_IMAGE_SIMPLE} />
            ) : (
              <Space direction="vertical" style={{ width: "100%" }} size={12}>
                {active.map((d) => (
                  <Card key={d.decision_id} size="small">
                    <Space style={{ justifyContent: "space-between", width: "100%" }} wrap>
                      <Space wrap>
                        <Tag color="green">当前有效</Tag>
                        {d.decided_at && <Tag>{d.decided_at}</Tag>}
                        <strong>{d.title}</strong>
                      </Space>
                      <Space>
                        <Button size="small" onClick={() => void openTimeline(d.decision_id)}>查看演变链</Button>
                        {d.meeting_id && (
                          <Button size="small" type="link" onClick={() => view(d.meeting_id, d.source_task_id ? { taskId: d.source_task_id, segmentIndex: d.source_segments[0] } : undefined)}>
                            定位原文
                          </Button>
                        )}
                      </Space>
                    </Space>
                    {d.summary && <Typography.Paragraph type="secondary" style={{ margin: "6px 0 0" }}>{d.summary}</Typography.Paragraph>}
                  </Card>
                ))}
              </Space>
            )}
          </Card>

          <Card title={`历史与未决记录（${others.length}） · 关联关系（${relations.length}）`} loading={loading}>
            {others.length === 0 ? (
              <Empty description="暂无已被替代、提议或否决的历史记录" image={Empty.PRESENTED_IMAGE_SIMPLE} />
            ) : (
              <Timeline
                items={others.map((d) => {
                  const meta = STATUS_TAG[d.status] || { label: d.status, color: "default" };
                  return {
                    color: meta.color === "default" ? "gray" : meta.color,
                    children: (
                      <div>
                        <Space wrap>
                          <Tag color={meta.color}>{meta.label}</Tag>
                          {d.decided_at && <Typography.Text type="secondary">{d.decided_at}</Typography.Text>}
                          <span>{d.title}</span>
                          <Button size="small" type="link" onClick={() => void openTimeline(d.decision_id)}>演变链</Button>
                        </Space>
                      </div>
                    ),
                  };
                })}
              />
            )}
          </Card>
        </>
      )}

      <Modal title="新建决策项目" open={createOpen} onCancel={() => setCreateOpen(false)} onOk={() => void createProject()} okText="创建" cancelText="取消">
        <Space direction="vertical" style={{ width: "100%" }}>
          <Input placeholder="项目名称（例如：星港数据中心）" value={newName} onChange={(e) => setNewName(e.target.value)} />
          <Input.TextArea placeholder="项目说明（可选）" value={newDesc} onChange={(e) => setNewDesc(e.target.value)} rows={3} />
        </Space>
      </Modal>

      <Modal
        title="从会议纪要导入决定"
        open={importOpen}
        onCancel={() => {
          importReqRef.current?.abort();
          setImportOpen(false);
          setImportMeetingId("");
          setImportDate("");
          setImportSearch("");
          setImportError("");
        }}
        onOk={() => void importFromMeeting()}
        okButtonProps={{ disabled: !importMeetingId || Boolean(importError && !importOptions.length) }}
        confirmLoading={importing}
        okText="导入"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: "100%" }}>
          {importError && (
            <Alert
              type="error"
              showIcon
              message={importError}
              action={<Button size="small" onClick={() => void loadImportMeetings(undefined, importSearch)}>重试</Button>}
            />
          )}
          <Select
            showSearch
            filterOption={false}
            searchValue={importSearch}
            onSearch={(query) => {
              importReqRef.current?.abort();
              setImportMeetings([]);
              setImportNextCursor(null);
              setImportError("");
              setImportSearch(query);
            }}
            loading={importLoading}
            placeholder="输入关键词搜索或选择已完成处理的会议"
            style={{ width: "100%" }}
            value={importMeetingId || undefined}
            labelRender={({ value, label }) => label || importKnownMeetings[String(value)]?.meeting_name}
            onChange={(v) => {
              setImportMeetingId(v || "");
              setImportSearch("");
            }}
            notFoundContent={importLoading ? "正在加载会议…" : importError ? "加载失败" : "未找到匹配的会议"}
            options={importOptions}
            popupRender={(menu) => (
              <>
                {menu}
                {importNextCursor && (
                  <Button
                    type="text"
                    block
                    loading={importLoading}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => void loadImportMeetings(importNextCursor, importSearch)}
                  >
                    加载更多会议
                  </Button>
                )}
              </>
            )}
          />
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            已加载 {importMeetings.length} 场会议{importNextCursor ? "（可继续搜索或加载更多）" : ""}
          </Typography.Text>
          <Input placeholder="业务会议日期（YYYY-MM-DD，可选）" value={importDate} onChange={(e) => setImportDate(e.target.value)} />
        </Space>
      </Modal>

      <Modal title="手动添加演变关系" open={relOpen} onCancel={() => setRelOpen(false)} onOk={() => void createRelation()} okText="保存" cancelText="取消">
        <Space direction="vertical" style={{ width: "100%" }}>
          <Select
            placeholder="源决定（较新正式决定 / 建议）"
            style={{ width: "100%" }}
            value={relFrom || undefined}
            onChange={(v) => setRelFrom(v)}
            options={decisions.map((d) => ({ value: d.decision_id, label: `${d.decided_at ? `[${d.decided_at}] ` : ""}${d.title}` }))}
          />
          <Select
            style={{ width: "100%" }}
            value={relType}
            onChange={(v) => setRelType(v)}
            options={[
              { value: "supersedes", label: "替代了 (supersedes)" },
              { value: "proposes_change", label: "提议修改 (proposes_change)" },
              { value: "rejects", label: "否决 (rejects)" },
            ]}
          />
          <Select
            placeholder="目标决定（较旧正式决定 / 被否决提议）"
            style={{ width: "100%" }}
            value={relTo || undefined}
            onChange={(v) => setRelTo(v)}
            options={decisions.map((d) => ({ value: d.decision_id, label: `${d.decided_at ? `[${d.decided_at}] ` : ""}${d.title}` }))}
          />
          <Input placeholder="变更或否决原因（可选）" value={relReason} onChange={(e) => setRelReason(e.target.value)} />
        </Space>
      </Modal>

      <Modal title="决定演变时间线" open={tlOpen} onCancel={() => setTlOpen(false)} footer={null} width={680}>
        {tlData && (
          <Timeline
            items={tlData.decisions.map((d) => {
              const meta = STATUS_TAG[d.status] || { label: d.status, color: "default" };
              const rels = tlData.relations.filter((r) => r.from_id === d.decision_id);
              return {
                color: meta.color === "default" ? "gray" : meta.color,
                children: (
                  <div>
                    <Space wrap>
                      <Tag color={meta.color}>{meta.label}</Tag>
                      {d.decided_at && <Tag>{d.decided_at}</Tag>}
                      <strong>{d.title}</strong>
                    </Space>
                    {rels.map((r) => (
                      <div key={r.relation_id} style={{ fontSize: 12, color: "#666", marginTop: 4 }}>
                        ↳ {REL_LABEL[r.relation_type] || r.relation_type}{r.effective === false ? "（关系已失效）" : ""}{r.reason ? `：${r.reason}` : ""}
                        <Popconfirm title="撤销这条演变关系？" description="系统将重新计算决定状态。" okText="撤销" cancelText="取消" onConfirm={() => removeRelation(r.relation_id)}>
                          <Button size="small" type="link" danger>撤销关系</Button>
                        </Popconfirm>
                      </div>
                    ))}
                  </div>
                ),
              };
            })}
          />
        )}
      </Modal>
    </div>
  );
}
