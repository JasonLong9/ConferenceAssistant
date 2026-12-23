# ConferenceAssistant · 智能会议知识管理

[![CI](https://github.com/JasonLong9/ConferenceAssistant/actions/workflows/validate.yml/badge.svg)](https://github.com/JasonLong9/ConferenceAssistant/actions/workflows/validate.yml)

面向中文多人会议的全流程 AI 应用。支持录音和文件上传、本地语音转写、发言人区分、自动会议纪要、决定与待办提取、可追溯的多轮会议问答。

**在线查看代码与实验，或在本机启动 8090 工作台体验完整流程。** 从 [部署指南](docs/deployment_v2.md) 获取配置和启动命令，从 [CI 最新成功运行](https://github.com/JasonLong9/ConferenceAssistant/actions/workflows/validate.yml) 下载带校验值的前端与运行包。

![会议纪要与原文定位演示（原创模拟数据）](docs/assets/meeting-detail-demo.png)

上图使用原创模拟会议数据，展示历史版本、纪要引用以及点击引用后的原文定位效果。

## 快速体验

安装 Docker 后执行：

```sh
docker compose -f docker-compose.profiles.yml --profile demo up -d --build
```

打开 [演示工作台](http://127.0.0.1:8090/app/)，无需模型密钥、GPU 和外部数据库。Lite 模式支持本地持久化文字资料并可配置实际模型 API，完整模式支持录音转写及生产检索栈。详见 [运行模式说明](docs/deployment_modes.md)。

## 可复现的评测结果

| 验收项目 | 实测变化 |
| --- | --- |
| 12 道跨会议问题严格筛查 | 6/12 → 11/12 |
| 冻结的 11 题 RAG 消融，时间范围 Recall@5 | 纯向量 55.6%，混合检索 63.0% |
| 92 个音频时间段的 PCM 读取 | 11.794s → 1.222s，波形逐样本一致 |
| 5 组公开录音专名命中（词表辅助） | 11/17 → 16/17 |
| 同批音频词表辅助 CER | 16.29% → 14.71% |
| V3 六组真实录音的冻结纪要词组命中 | 决定 3/7 → 4/7，待办 14/17 → 16/17 |
| 正式索引三题检索对照平均耗时 | 固定精排 13.89s，自适应 7.40s |
| 自动化回归 | 后端与评测测试、前端构建、浏览器冒烟测试 |

上述为冻结的小规模评测，详细数据、标注来源、时延开销和剩余误差见 [扩展评测报告](docs/p2_expanded_evaluation.md)、[RAG 消融报告](docs/p1_evaluation.md) 与 [核心功能复验](docs/p0_release_validation.md)。

词表辅助实验合计约 182 秒公开录音；跨会议严格筛查包含真实录音和受控情境，用于衡量事实词组及来源覆盖。引用可定位和回答语义支持分别核验。

## 核心功能

| 模块 | 功能 |
| --- | --- |
| 会议处理 | 上传音视频与文档、浏览器录音、暂停继续、断网补传、异步处理与进度反馈 |
| 中文语音 | faster-whisper Large-v3、GPU 批处理、单份上传的可选专名词表与定向复核、SenseVoice 复核、WeSpeaker 会内匿名发言人区分 |
| AI 纪要 | Xing4.1-Preview 分批生成、独立缺口复核、人工编辑标记、决定和待办、Word/PDF 导出 |
| RAG 问答 | BM25 与 BGE 向量混合召回、RRF、按证据缺口启用 ONNX 精排、跨会议范围检索、LangGraph 证据核验与拒答、原文和录音跳转 |
| 会议工作台 | 登录、会议库、历史版本及版本绑定问答、收藏归档、标签、跨会议待办关联与进展追踪 |
| 后端可靠性 | 任务租约、断点与重试、幂等上传、SSE、JWT/RBAC、版本化索引 |

## 系统架构

```mermaid
flowchart LR
    UI["React + TypeScript<br/>Ant Design"] <-->|REST / SSE| API["FastAPI<br/>权限 / 会议 / 任务 / 问答"]
    API <-->|任务及元数据| DB[("MySQL")]
    Worker["独立处理 Worker"] <-->|租约 / 断点 / 结果| DB
    API --> Files[("共享录音与结果目录")]
    Files <--> Worker
    Worker --> ASR["Whisper + SenseVoice<br/>WeSpeaker"]
    ASR --> Notes["会议纪要 / 决定 / 待办"]
    Notes --> LLM["Xing4.1-Preview<br/>模型 API"]
    Worker --> Files
    API --> Index["版本索引"]
    Index --> Milvus[("Milvus")]
    Index --> DB
    API --> RAG["LangGraph<br/>证据检查 / 生成 / 引用核验"]
    RAG --> Search["BGE + BM25<br/>RRF + Reranker"]
    Search --> Milvus
    Search --> DB
    Search --> Redis[("Redis 候选缓存")]
    RAG --> LLM
```

历史版本问题使用对应处理结果的原文进行独立检索。人工编辑的纪要保存来源状态，未核验的改写不会作为 AI 的原文证据。

在 AI 问答中选择“跨会议检索”，可以指定 2–8 场会议比较决定、讨论和待办，每条引用对应所属会议及原文时间。待办中心支持关联不同会议的后续工作、更新状态及进展说明，并按负责人和关联组查看完成情况。

比较决定时区分正式修订、待确认意见和不同项目。待办进展保留状态、负责人和截止日期的前后记录，允许解除误关联。上传音视频时可选填项目名称、人名、机构或品牌，词表仅用于该次上传的语音识别。

真实会议信息检索及正式环境验收数据见 [P2 跨会议评测](docs/p2_evaluation.md) 和 [跨会议冲突、进展及专名扩展评测](docs/p2_expanded_evaluation.md)。

## 快速开始

建议使用 Windows 11 或支持 Python 3.12 的开发环境、Node.js 22、FFmpeg。GPU 加速需要可用 CUDA 及本机模型文件。

1. 安装 Python 依赖与 FFmpeg，准备语音、声纹、BGE 和精排模型。
2. 配置本机 `.env`，启动 MySQL、Milvus 与 Redis 容器。
3. 构建前端，启动 FastAPI 和处理 Worker。
4. 创建本机管理员，打开 [http://127.0.0.1:8090/app/](http://127.0.0.1:8090/app/)。

详细的可复现命令与变量说明见 [部署指南](docs/deployment_v2.md)。早期 8080 音频服务、独立实验和对应 Docker 配置归档于 [legacy](legacy/README.md)，现行工作台的数据库 Compose 配置在 `deploy/`。

## 真实评测与技术对照

项目维护公开语料清单、真实接口测试脚本、模型调用量与检索评测。真实会议录音与人工逐字稿保存在本机忽略目录。

评测基线使用 `eval-p0-baseline`、`eval-p1-baseline` 等版本标签，可通过 `git rev-parse <标签>` 获取对应提交并按评测文档复现。受控情境、AI 辅助复核和人工标注语料分别记录。

完整 P0/P1/P2 开发任务、核验依据和剩余质量项见 [开发任务验收清单](docs/acceptance_checklist.md)。

- [P0 可信问答与独立会议评测](docs/p0_evaluation.md) 记录真实中文会议、版本引用、决定待办与问答测试。
- [纪要提取与录音复核专项](docs/p0_resolution_quality.md) 记录 V3 冻结评测与同一小时级录音的决定、待办、引用及耗时对照。
- [P1 中文转写及 RAG 消融实验](docs/p1_evaluation.md) 对比中文专名、转写误差、处理速度、不同检索模式及模型调用成本。
- [历史离线精排实验](docs/offline_reranker.md) 和 [混合检索与数据库验证](docs/milvus_mysql_retrieval.md) 提供原始技术选型实验。

不同录音和机器配置的耗时不能直接归因于代码改动。引用文字匹配、答案关键词覆盖、决定待办事实命中及人工语义判断分别报告。

## 开发与自动化验证

后端单元测试使用确定性模型或本地测试数据，不需要真实外部模型密钥。

```powershell
python -m unittest discover -s tests/rag -p "test_*.py" -v
python -m unittest discover -s tests/evaluation -p "test_*.py" -v
Set-Location frontend
npm ci
npm run build
```

GitHub Actions 在 main、Pull Request 和手动触发时运行后端及评测回归、前端构建和浏览器冒烟测试。浏览器测试覆盖会议库分页与服务端搜索、问答引用和拒答。main 的验证通过后自动生成并发布完整运行包及 SHA256 校验值，可从 Actions 制品下载部署。真实 Xing 与公开音频评测按需手动运行。

## 项目结构

| 路径 | 说明 |
| --- | --- |
| `frontend/src/` | React 工作台和会议详情 |
| `meeting_rag/` | FastAPI、任务处理、音频识别、RAG、权限及数据层 |
| `scripts/` | 启动、迁移、真实接口与评测脚本 |
| `eval_data/`、`evaluation/` | 评测清单、检索指标与实验 |
| `tests/rag/` | 后端自动化测试、离线与真实接口浏览器测试 |
| `deploy/` | MySQL、Milvus、Redis 配置 |
| `legacy/` | 早期 8080 音频服务、实验及第三方依赖 |
| `docs/` | 部署、技术实验与验收文档 |

## 数据与模型

语音识别、声纹、向量检索和重排在本地执行。云端 AI 纪要和问答向所选模型服务发送必要的会议文字。使用本机 `.env` 保管密钥，录音、模型权重、数据库和私人会议内容保留在本地。发言人编号用于会内区分，需要人工确认真实身份。
