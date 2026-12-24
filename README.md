# ConferenceAssistant · 中文会议知识管理与可信问答

[![CI](https://github.com/JasonLong9/ConferenceAssistant/actions/workflows/validate.yml/badge.svg)](https://github.com/JasonLong9/ConferenceAssistant/actions/workflows/validate.yml)

**痛点**：多人中文会议动辄 1 小时以上——纪要容易漏掉关键决议或把建议误写成决定，后续问答常无出处、无法回听核实，跨会议待办和决策变更也难以追踪。
**核心体验**：登录 → 上传/录音 → 本地转写与发言人区分 → 自动纪要（区分决定/待办/要点） → **可定位原文行号与录音时间的混合 RAG 问答** → 跨会议待办关联与决策演变追踪。

- **从源码体验免密钥 Demo**（内置原创模拟会议，**非现场推理**）：`docker compose -f docker-compose.profiles.yml --profile demo up -d --build`，打开 [http://127.0.0.1:8090/app/](http://127.0.0.1:8090/app/)。
- **运行包用户**请按 [完整部署指南](docs/deployment_v2.md) 配置后端并使用包内已构建的前端。Demo/Lite 镜像构建、开发和测试命令需要完整源码。
- **部署与配置**：[运行模式说明](docs/deployment_modes.md) · [完整部署指南](docs/deployment_v2.md) · [CI 工作流](https://github.com/JasonLong9/ConferenceAssistant/blob/main/.github/workflows/validate.yml)

![会议纪要与原文定位演示（原创模拟数据）](docs/assets/meeting-detail-demo.png)

> 上图为**原创模拟会议数据**（非真实企业数据，亦非现场 LLM 推理），展示历史版本切换、纪要引用标记及点击后高亮原文片段的效果。

## 三种运行模式对比

| 模式 | 端口 | 目标场景 | 外部依赖与成本 | 支持能力 | 限制 |
| --- | --- | --- | --- | --- | --- |
| **Demo** | `127.0.0.1:8090` | 快速体验、面试展示 | 无 GPU、无 API Key、无数据库（零成本） | 内置 `mock-meeting` / `demo-harbor-1/2` 模拟会议、引用定位与拒答演示 | 固定模拟回复，非实时模型推理 |
| **Lite** | `127.0.0.1:8091` | 本地轻量文档知识库 | SQLite + Chroma + BM25；可选模型 API（默认 `mock` 原文直出） | 上传文字资料、持久化存储与索引、原文行号引用检索 | 不含音视频 ASR 转写；默认回环监听无公网登录 |
| **Full** | `127.0.0.1:8090` | 完整中文会议生产链路 | MySQL 8 + Milvus + Redis + 本机 ASR/BGE/精排模型 + LLM API（按 token 计费） | GPU 中文转写与发言人区分、自动纪要、混合/自适应 RAG、HTTP Range 206 录音定位、JWT/RBAC、Prometheus/Grafana 监控 | 完整 ASR 建议 CUDA GPU；未配置 API Key 时退回本地摘要 |

```sh
# Demo（无需 .env 或 GPU；若 8090 已被占用，请先停用冲突服务或改用独立端口）
docker compose -f docker-compose.profiles.yml --profile demo up -d --build

# Lite（本地持久化文字资料，可选传入 SILICONFLOW_API_KEY 启用生成）
docker compose -f docker-compose.profiles.yml --profile lite up -d --build

# 完整模式见 docs/deployment_v2.md（deploy/mysql, deploy/milvus, deploy/redis + API + Worker）
```

> 监控面板（可选叠加，针对已有 8090 API）：`docker compose -f docker-compose.profiles.yml --profile observability up -d`。

## 一条可验证的“问题 → 原文 → 录音”路径

1. **Demo 模式（可立即复现）**：在 AI 问答选择 `demo-harbor-1`（模拟数据）→ 提问「预算是多少？」→ 返回 `120万元 [demo-h1-001]` → 点击引用定位至任务文档 **第 1 行**；选择「跨会议检索」并包含 `demo-harbor-1` 与 `demo-harbor-2` → 提问「星港预算有什么变更？」→ 同时列出 4 月 2 日（120 万元）与 4 月 9 日（调整为 135 万元）两处来源；提问「身份证号码」→ 拒答。
2. **Full 模式（实测路径）**：在 64:43 台北公开会议录音（124 MB WAV）中，详情页通过带作用域的 HttpOnly Cookie 发起原生 **HTTP Range 206** 请求，无需下载整份 WAV：点击专题引用跳转至 `59:37.594` 实测耗时 **0.762s**，决策知识库引用跳转至 `01:12.680` 耗时 **0.280s**（见 [纪要与录音复核报告](docs/p0_resolution_quality.md)）。

## 可复现的评测结果与已知局限

> 所有数据按口径与版本分列；**引用可定位 ≠ 整句语义正确**，**关键词/词组筛查 ≠ 人工语义准确率**。当前尚未开展双人人工盲评（人工复核 **0 人**）。

| 评测项 | 关键结果（实测） | 数据规模与口径说明 | 来源 |
| --- | --- | --- | --- |
| **V3 跨会议 QA（24 题）** | 严格通过 `17/24 (70.8%) → 22/24 (91.7%)`；事实 `65/72 → 70/72`；二次逐字引文审计 `67/67 (100%)`；音频 Range 206 `47/47`；P95 `52.391s → 30.061s` | 历史单轮快照（含 11 场公开录音 + 5 场原创受控文本会议）；费用下降主要因 `73.7%` 前缀缓存命中，非算法降本 | [Benchmark V3](docs/benchmark_v3_evaluation.md) |
| **五方案轮换 RAG 消融（60 次）** | `BM25` `R@5 0.5698 / 6.924s` · `Vector` `0.6053 / 9.010s` · `Hybrid` `0.6682 / 8.781s` · `Hybrid+Rerank` `0.6666 / nDCG@5 0.7478 / 18.099s` · `Adaptive` `0.6682 / 36/41 (87.8%) / 14.717s`（精排触发 `91.7%`） | 12 题 × 5 方案轮换端到端调用；关闭纪要辅助与跨片扩展以隔离检索器。最终发布主张支持率均为 100%（内部候选核验 `54.8%–64.2%`） | [P2-B 消融报告](docs/p2b_adaptive_rag_report.md) |
| **冻结 V3 纪要三轮在线评测（局限披露）** | 一对一参考 F1：决定 **`34.64%`**（SD `0.92pp`）、待办 **`47.07%`**（SD `2.07pp`）；召回 **`42.86% / 78.43%`**（宽松 `14/17`）；离线补丁重放 F1 **`35.37% / 48.20%`**；**619/619 引用可定位**；**8/8 负对照通过** | 6 场真实公开录音（`Xing4.1-Preview`）；均耗 `170.603s`，参考价估算 `¥0.035/轮`；后两轮 5 组议会负例为事后补测。**未达 85% 历史目标，人工复核 0 人，新输出语义精确率未评** | [纪要与录音复核](docs/p0_resolution_quality.md)（含 Round4 数据） |
| **PCM 音频窗口复用微基准** | 92 个时间段解码 **11.794s → 1.222s（-89.6%）**，解码 92→6 次，92/92 波形逐样本一致 | 10:27 公开录音无并行单测（单项微基准，非端到端转写加速比） | [P1 报告](docs/p1_evaluation.md) |
| **精排 CPU 线程优化** | 2 线程 `4231.15ms` → 4 线程 **`2751.57ms`（-35.0%）** | 11 题检索层对照，11/11 前 5 排序 ID 不变 | [P1 报告](docs/p1_evaluation.md) |
| **可选领域词表保护合并** | 专名命中 `11/17 → 16/17 (94.12%)`，CER `16.29% → 14.71%`，9 干扰词 0 误入；耗时 `+34.8%` | 5 组公开短录音（182s），模拟知情用户输入词表，**非盲测泛化** | [P2 扩展评测](docs/p2_expanded_evaluation.md) |
| **12 题跨会议混合筛查** | 严格通过 `6/12 → 11/12`，事实 `30/36 → 35/36`，30/30 引用可定位 | 5 组公开语音 + 5 场原创受控情境（非企业真实标注） | [P2 扩展评测](docs/p2_expanded_evaluation.md) |

## 核心功能

| 模块 | 主要能力 |
| --- | --- |
| 会议摄入与可靠性 | 音视频/文档上传、浏览器录音与断网补传、独立 Worker 任务租约与心跳、断点与重试、幂等上传、SSE 进度 |
| 中文语音处理 | faster-whisper Large-v3（GPU 批处理）、可选单次上传领域词表与保护合并、SenseVoice 复核、WeSpeaker 匿名发言人区分 |
| 自动纪要与校验 | Xing4.1-Preview 分批提取、缺口与闭幕复核、建议/决定边界保护、数字方向与联合责任方校验、人工编辑标记、Word/PDF 导出 |
| 可信 RAG 问答 | 繁简折算 BM25 + BGE ONNX 向量混合召回、RRF、按复杂度与置信度启用 ONNX 精排、LangGraph 生成/核验/拒答 |
| 跨会议追踪与权限 | 2–8 场跨会议比较、待办中心关联与进展事件追踪、决策生命周期管理（未决提议拦截、撤销恢复）、JWT/RBAC 隔离 |

## 系统架构（组件可定位至源码）

```mermaid
flowchart LR
    UI["React + TS + Ant Design<br/>frontend/src/"] <-->|REST / SSE / Range 206| API["FastAPI 网关与业务路由<br/>meeting_rag/agent_api.py + api/"]
    API <-->|任务 / 元数据 / 权限 / 决策图| DB[("MySQL 8 / SQLite<br/>auth.py · decision_graph.py")]
    Worker["独立处理 Worker<br/>scripts/run_processing_worker.py<br/>meeting_rag/processing.py"] <-->|租约 / 心跳 / 断点| DB
    API --> Files[("共享录音与结果目录")]
    Files <--> Worker
    Worker --> ASR["Whisper + SenseVoice + WeSpeaker<br/>audio_speakers.py · asr_review.py"]
    ASR --> Notes["分批纪要与证据校验<br/>meeting_rag/minutes.py"]
    Notes --> LLM["Xing4.1-Preview API<br/>real_agent.py"]
    Worker --> Files
    API --> Index["版本化索引"]
    Index --> Milvus[("Milvus / Lite Chroma")]
    Index --> DB
    API --> RAG["LangGraph 核验与拒答<br/>real_agent.py · agent.py"]
    RAG --> Search["BM25 + BGE + RRF + ONNX Reranker<br/>retrieval/adaptive.py · reranker.py"]
    Search --> Milvus
    Search --> DB
    Search --> Redis[("Redis 候选缓存<br/>search_cache.py")]
    RAG --> LLM
```

- **版本隔离**：历史版本问答读取对应处理结果的原文，人工编辑纪要保留来源状态，不充当 AI 原文证据。
- **跨会议连续性**：待办与决策图支持同项目时间线追踪、连续滞留识别与权限范围过滤，避免未授权或跨项目误串。

## 快速开始（源码完整模式）

环境要求：Python 3.12、Node.js 22、FFmpeg/FFprobe、Docker Compose v2（GPU 转写需 CUDA 及本机模型权重）。

1. 安装 Python 依赖与 FFmpeg，准备 Whisper、BGE 与 ONNX 精排权重（详见 [部署指南](docs/deployment_v2.md)）。
2. 复制 `.env.example` 为 `.env`，配置 MySQL、Milvus、Redis 与模型密钥。
3. 启动依赖容器、构建前端、创建管理员账号，分别启动 `scripts/run_agent_api.py` 与 `scripts/run_processing_worker.py`。
4. 访问 [http://127.0.0.1:8090/app/](http://127.0.0.1:8090/app/)。

早期 8080 音频服务与独立实验归档于 [legacy](legacy/README.md)。

## 自动化验证与持续交付

```powershell
# 后端、评测、标注离线回归（无需真实模型密钥）
.\.venv-rag\Scripts\python.exe -X utf8 -B -m unittest discover -s tests/rag -p 'test_*.py' -q
.\.venv-rag\Scripts\python.exe -X utf8 -B -m unittest discover -s tests/evaluation -p 'test_*.py' -q
.\.venv-rag\Scripts\python.exe -X utf8 -B -m unittest discover -s tests/annotation -p 'test_*.py' -q

# 前端生产构建
Set-Location frontend; npm ci; npm run build

# 轻量部署容器烟测
python scripts/verify_lightweight_modes.py
```

[GitHub Actions (`validate.yml`)](https://github.com/JasonLong9/ConferenceAssistant/blob/main/.github/workflows/validate.yml) 覆盖三套 Python 回归、Ruff 高信噪检查、MySQL 8 + Redis 服务容器集成、TypeScript/Vite 构建、Playwright 浏览器冒烟、Demo/Lite 容器烟测、运行时 ZIP 打包与 SHA-256 校验。**推送 `v*` 标签才会触发 GitHub Release**。

## 项目结构

| 路径 | 说明 |
| --- | --- |
| `frontend/src/` | React + Ant Design 工作台、会议详情、待办中心与决策追踪 |
| `meeting_rag/` | FastAPI、处理 Worker、语音转写与复核、纪要提取、RAG、权限与决策图 |
| `scripts/` | API/Worker 启动、建账、打包（`build_delivery.py`）与评测脚本 |
| `eval_data/`、`evaluation/` | 评测清单、排序指标（含 `nDCG@5`）与实验 |
| `tests/{rag,evaluation,annotation}/` | 后端、评测、标注回归及浏览器冒烟 |
| `deploy/` | MySQL、Milvus、Redis 与 Prometheus/Grafana 监控配置 |
| `docs/` | 部署指南、技术实验报告、架构与验收清单 |
| `legacy/` | 早期 8080 音频服务、实验与第三方依赖归档 |

## 延伸阅读

- [运行模式与模块化结构](docs/deployment_modes.md) · [部署指南（8090）](docs/deployment_v2.md) · [处理流程说明](docs/processing_pipeline.md)
- [Benchmark V3 评测报告](docs/benchmark_v3_evaluation.md) · [P2-B 自适应 RAG 消融](docs/p2b_adaptive_rag_report.md) · [纪要提取与录音复核](docs/p0_resolution_quality.md)
- [P0 核心功能复验](docs/p0_release_validation.md) · [P1 中文转写与消融](docs/p1_evaluation.md) · [P2 跨会议与专名扩展](docs/p2_expanded_evaluation.md) · [开发验收清单](docs/acceptance_checklist.md)

## 数据与隐私

语音识别、声纹、向量检索与精排在本地执行；仅云端 AI 纪要与问答会向所选模型服务发送必要文本。密钥、录音、模型权重、数据库及私人会议内容仅保存在本机 `.env` / 忽略目录中。匿名发言人编号需人工确认真实身份。
