import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Empty, Input, Modal, Select, Space, Tag, Timeline, Typography, message } from "antd";
import { BranchesOutlined, PlusOutlined, ReloadOutlined, ThunderboltOutlined, WarningOutlined } from "@ant-design/icons";
import type { AudioLocation, Workspace } from "./useWorkspace";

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
  const [tlData, setTlData] = useState<{ decisions: Decision[]; relations: Relation[] } | null>(null);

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

  const active = decisions.filter((d) => d.status === "active");
  const others = decisions.filter((d) => d.status !== "active");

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
                        ↳ {REL_LABEL[r.relation_type] || r.relation_type}{r.reason ? `：${r.reason}` : ""}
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
