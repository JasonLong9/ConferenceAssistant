# 运行模式与模块化结构（第四阶段 P1）

## 三种运行模式

| 模式 | 目标用户 | 依赖 | 启动方式 |
| --- | --- | --- | --- |
| **Demo** | 面试官、GitHub 访客 | 无 GPU、无密钥、无外部数据库 | `docker compose -f docker-compose.profiles.yml --profile demo up -d` 或 `python scripts/run_agent_api.py --mock` |
| **Lite** | 普通开发者 | SQLite + 本地轻量存储 + 可选模型 API | `docker compose -f docker-compose.profiles.yml --profile lite up -d` |
| **Full** | 完整业务环境 | MySQL + Milvus + Redis + GPU Worker + Prometheus/Grafana | 按 [deployment_v2.md](deployment_v2.md) 启动 `deploy/{mysql,redis,milvus}`（可叠加 `--profile observability`）及 API/GPU Worker |

Demo 启动后访问 `http://127.0.0.1:8090/app/`，使用内置模拟会议体验会议库、问答引用定位和拒答，模拟数据与正式目录隔离。Docker 启动会自动构建前端；直接运行 Python 前先在 frontend 执行 `npm ci` 和 `npm run build`。

Lite 访问 `http://127.0.0.1:8091/app/`，支持本地文字上传、持久化索引和原文检索。默认从检索结果直接展示原文，不生成模型答案。使用 Xing 时设置 `CONFERENCE_MODEL_MODE=xing` 和本机 `SILICONFLOW_API_KEY`，再启动 Lite，API 与 Worker 使用同一配置。音频转写需要 Full 模式及本机 ASR 模型。两种轻量模式默认仅映射本机回环端口，不提供公网登录服务。

## 模块化目录结构

### 后端渐进式拆分（保持 100% 路由与导入兼容）

```text
meeting_rag/
├── agent_api.py             # 应用装配、问答工作流与处理流水线入口（兼容 re-export）
├── api/
│   ├── __init__.py          # 统一导出
│   ├── schemas.py           # Pydantic 请求模型
│   ├── provenance.py        # 引用行号定位与结果脱敏投影
│   ├── observability.py     # X-Trace-Id 中间件与 /metrics 端点
│   ├── meetings.py          # 会议库、筛选分页、标签、收藏/归档、重命名、删除
│   ├── actions.py           # 待办中心 CRUD、跨会关联、进展追踪、幂等导入
│   └── exports.py           # Word (.docx) / PDF (.pdf) 导出
├── observability.py         # 零强制依赖 Prometheus 指标与 OpenTelemetry Tracing
├── bm25.py / hybrid.py / reranker.py / milvus_index.py
├── agent.py / real_agent.py
├── minutes.py / audio_speakers.py / asr_review.py
└── processing.py / auth.py / auth_api.py / workspace_meta.py / qa_history.py
```

### 前端渐进式拆分

```text
frontend/src/
├── hooks/
│   ├── types.ts             # 会议/任务/问答/待办共享 TypeScript 类型
│   └── helpers.ts           # 会话持久化、HTTP 错误翻译、SSE 进度流
├── useWorkspace.ts          # 核心工作区状态（向后兼容 re-export 全部类型）
├── main.tsx / MeetingDetail.tsx / ActionCenter.tsx / Dialogs.tsx / display.tsx
└── recordingBackup.ts
```

## CI/CD 升级内容

[validate.yml](../.github/workflows/validate.yml) 已涵盖：
- `tests/rag` 后端回归 + `tests/evaluation` 评测回归 + `tests/annotation` 标注回归
- **Coverage.py** 覆盖率统计与制品上传
- **Ruff** 代码规范检查（高信噪规则）
- **MySQL 8 + Redis 服务容器集成测试**（独立 CI 任务）
- TypeScript 类型检查 + Vite 生产构建 + Playwright 真实浏览器冒烟
- `main` 分支完整运行包 ZIP + SHA256 持续交付，以及 **`v*` 标签自动发布 GitHub Release**
