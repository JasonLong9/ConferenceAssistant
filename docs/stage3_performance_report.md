# 系统性能、RAG 消融与可观测性报告（第三阶段 P1）

本报告基于本机真实生产栈实测（无模拟指标、无外推伪造），明确记录硬件、数据规模、并发量、故障注入及 1 小时会议成本核算。原始 JSON 数据保存在本机 `.tmp/stage3-perf/report.json`。

## 1. 实验环境与数据规模

| 项目 | 配置 / 规模 |
| --- | --- |
| CPU | 13th Gen Intel Core i7-13700H（14 核 / 20 线程） |
| 内存 | 15.7 GB RAM（本机同跑 Docker + Worker + API 时空闲约 0.7 GB） |
| GPU / 显存 | NVIDIA GeForce RTX 4060 Laptop GPU（**8,188 MiB VRAM**，驱动 610.62） |
| 运行时 | Windows / Python 3.12.8 / FastAPI 单进程 Uvicorn（`--port 8090 --retrieval adaptive`） |
| 数据基础设施 | Docker Healthy：MySQL（`max_connections=151`）、Redis、Milvus |
| 语音与检索模型 | faster-whisper Large-v3 GPU + SenseVoice 缺口复核 + 中文 WeSpeaker + BGE ONNX Embedding + BGE ONNX Reranker（4 线程） |
| 生成模型 | 硅基流动 `XingChenAGI/Xing4.1-Preview`（真实 API 调用） |
| 线上数据规模 | **65 场就绪会议**、**3,949 个分块**、**96 个已完成处理任务**、**96 个已完成索引任务** |

## 2. 可观测性与压测组件

- **Prometheus `/metrics` 端点**（[observability.py](../meeting_rag/observability.py)）：零强制第三方依赖，支持本机回环抓取或持 `TASK_STREAM_PERMISSIONS` JWT 访问（外部匿名请求返回 401）。覆盖：
  - API：`ca_http_requests_total`、`ca_http_request_duration_seconds`（Histogram，含 P50/P95/P99）
  - RAG：`ca_rag_search_total`、`ca_rag_search_duration_seconds`、`ca_rag_rerank_total`、`ca_rag_rerank_duration_seconds`
  - LLM：`ca_llm_requests_total`、`ca_llm_duration_seconds`（非流式完整响应耗时，注：尚未接入 SSE 流式 TTFT）、`ca_llm_tokens_total`、`ca_llm_estimated_cost_cny_total`
  - Redis：`ca_redis_cache_requests_total{result=hit|miss|error|circuit_open}`、`ca_redis_degrade_total`
  - DB：`ca_db_queries_total`、`ca_db_query_duration_seconds`、`ca_db_slow_queries_total`（>200ms）、`ca_db_connections_active` / `max`
  - Worker / ASR：`ca_worker_tasks_total`、`ca_worker_index_jobs_total`、`ca_worker_oldest_queued_seconds`、`ca_worker_retries_total`、`ca_asr_gpu_vram_used_mib` / `total_mib` / `utilization_percent`
- **OpenTelemetry 请求链路追踪**：响应头自动附带 W3C `X-Trace-Id`，接入 `http.request → rag.search → rag.rerank → llm.complete` Span；仅在显式配置 `OTEL_EXPORTER_OTLP_ENDPOINT` 时启用 OTLP 导出。
- **部署模板与压测脚本**：[prometheus.yml](../deploy/observability/prometheus.yml)、[grafana-dashboard.json](../deploy/observability/grafana-dashboard.json)（11 个核心监控面板）、[docker-compose.observability.yml](../deploy/observability/docker-compose.observability.yml)、[loadtest_locust.py](../scripts/loadtest_locust.py)、[run_stage3_perf.py](../scripts/run_stage3_perf.py)。

## 3. Benchmark V3 检索消融升级

在真实 MySQL + Milvus + Redis + BGE ONNX + ONNX Reranker 上评估 Benchmark V3 全部 **20 道正向跨会议/单会议问题**（`top_k=8`，预热后稳态测速）：

| 检索模式 | 完整证据覆盖 | 事实召回 | 必含会议命中 | MRR（首个必含会议） | P50 耗时 | P95 耗时 | P99 耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `vector` | 13/20 (65.0%) | 60/72 (83.3%) | 41/45 | 0.9100 | 216.50 ms | 270.92 ms | 300.99 ms |
| `bm25`（含繁简折算） | 14/20 (70.0%) | 61/72 (84.7%) | 44/45 | 0.9125 | **67.11 ms** | **181.95 ms** | **287.59 ms** |
| `hybrid`（RRF） | **15/20 (75.0%)** | **65/72 (90.3%)** | **45/45** | 0.9100 | 241.87 ms | 631.58 ms | 637.98 ms |
| `rerank`（ONNX） | 14/20 (70.0%) | 63/72 (87.5%) | **45/45** | **0.9500** | 2,219.25 ms | 3,549.31 ms | 3,592.91 ms |

结论：引入 OpenCC 繁简折算后，`bm25` 在繁体议会/台北会议上显著改善（必含会议命中 44/45，P50 仅 67ms）；`hybrid` 获得最高综合事实召回（65/72）；`rerank` 将 MRR 提升至 0.95，但 P95 达 3.55s（约为 `hybrid` 的 5.6 倍）。正式环境采用 `adaptive`（默认 `hybrid`，证据不足重试时按需触发 `rerank`）在召回率与延迟之间取得最佳权衡。

## 4. 回答四个关键面试问题（实测证据）

### Q1：100 个用户同时提问会发生什么？

| 压测场景 | 并发 | 总请求 | QPS | P50 | P95 | P99 | 错误率 | MySQL 峰值连接 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET /api/agent/mode`（15s 压测） | 100 | 3,026 | **228.37** | 424.74 ms | 532.70 ms | 574.26 ms | **0.00%** | 6 / 151 |
| `GET /api/agent/meetings/page?limit=20&archived=false`（15s） | 100 | 759 | **54.00** | 1,664.85 ms | 2,375.23 ms | 2,664.57 ms | **0.00%** | 7 / 151 |
| `POST /api/agent/ask` 纪要概览（100 突发） | 100 | 100 | **42.45** | 1,794.06 ms | 2,310.33 ms | 2,316.98 ms | **0.00%** | **35 / 151** |
| `POST /api/agent/ask` 真实跨会 LLM RAG（10 突发） | 10 | 10 | **0.44** | 11,681.29 ms | 22,601.96 ms | 22,601.96 ms | **0.00%** | 11 / 151 |

- **Redis 缓存效果（直接 vector 检索）**：冷查均值 **188.31 ms** → 命中均值 **73.64 ms**（提速 **60.9%**）。
- **结论与诚实边界**：
  - 轻量接口、分页查询与纪要概览路径在 100 并发下均 **0% 错误率**稳定完成；`meetings/page` 受单进程 Uvicorn 与 `mysql_tasks.py` **每查询新建连接（无连接池）**影响，P95 达 2.38s。
  - 出于外部 API 配额保护，真实 LLM 跨会 RAG 实测并发为 **10**（10/10 成功、无 429/超时，QPS 0.44）。按该实测吞吐线性估算，**100 用户同时触发未缓存跨会议 LLM 问答时，若无并发限流与异步队列，尾部等待将达到数分钟级**；生产需补充连接池、多 API 副本、LLM 并发限流与流式输出（SSE）。

### Q2：同时上传 10 份一小时录音，GPU 会不会显存不足？

- **不会 OOM**。系统通过 MySQL `processing_tasks` 耐久队列 + `worker.lock` 单 GPU Worker 进程锁**串行消费**，同时上传 10 份文件只会增加磁盘和队列行数，不会增加 GPU 显存占用。
- **实测显存与 GPU 利用率**（RTX 4060 Laptop 8,188 MiB，132 次 `nvidia-smi` 采样）：
  - 空闲常驻（已加载 faster-whisper Large-v3）：**3,207 MiB**（39.2%）
  - 真实转写+声纹峰值（296s `aishell_daily`）：**4,359 MiB**（**53.2%**，剩余 **3,829 MiB**，GPU 利用率峰值 **100%**）
  - *对比警示*：若在同一张 8 GB 卡强行并起 **2 个 GPU Worker**，预计峰值 `2 × 4.36 GB ≈ 8.7 GB > 8.19 GB` 将触发 **OOM**。
- **实测端到端 RTF（处理总耗时 / 音频时长）**：
  - `aishell_fresh`（545s）：144.996s → **RTF 0.266**
  - `aishell_bakery`（581s）：114.195s → **RTF 0.197**
  - `aishell_daily`（296s）：72.205s → **RTF 0.244**（本轮显存探针 81.68s → **RTF 0.276**）
  - 历史 `taipei_agenda`（64:43 = 3,883s）：上传至可问答 9:35（575s）→ **RTF 0.148**
- **10 份一小时录音排队推演**：按实测 RTF **0.15–0.28** 串行计算，单份 1 小时录音约需 **9–17 分钟**，第 10 份累计完成时间约 **1.5–2.8 小时**，显存全程稳定 ≤4.4 GB。

### Q3：Redis 或 Milvus 宕机后会发生什么？

| 故障注入（真实停止容器） | 核心行为 | 实测指标 | 恢复耗时（重启至 healthy） |
| --- | --- | --- | ---: |
| **Redis 宕机** | **优雅降级**（0.15s 超时 + 5s 熔断窗口，直连 Milvus） | `hybrid` 检索正常返回 **4 条**（318.67ms），`ca_redis_degrade_total` **+1**；`/api/agent/meetings/page` 返回 **HTTP 200** | **6.34 s** |
| **Milvus 宕机** | **Fail-closed（向量路径报错），BM25 与纪要概览仍可用** | 未缓存 `hybrid` 在 **32.88s**（pymilvus 30s gRPC 重试）后抛 `MilvusException`；`bm25` 仍正常返回（**33.71ms**）；纪要概览 API 返回 **HTTP 200** | **15.07 s**（向量检索实测恢复） |

*已知改进项*：Milvus 不可用时当前 `hybrid` 耗时 32.88s 报错，后续可将 gRPC 搜索超时收紧至 5–8s，并支持只读 BM25 自动降级（显式标注仅词法结果）。

### Q4：一小时会议的实际处理成本是多少？

基于 Benchmark V3 实测 token 用量与参考单价（输入 ¥0.30 / 缓存 ¥0.015 / 输出 ¥1.20 每百万 tokens，实际以服务商账单为准）：

| 真实会议样本 | 时长 | 纪要耗时 | Prompt / Completion Tokens | 实测 LLM 纪要成本 | 折合每小时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `aishell_fresh` | 9:05 | — | 4,643 / 355 | ¥0.001126 | ¥0.0074 |
| `aishell_bakery` | 9:41 | — | 4,156 / 417 | ¥0.001091 | ¥0.0068 |
| `aishell_daily` | 4:56 | — | 2,862 / 255 | ¥0.000599 | ¥0.0073 |
| `aishell_clothing` | 37:13 | 38.017s | 41,766 / 4,331 | ¥0.014006 | **¥0.0226** |
| `taipei_agenda` | 64:43 | 23.132s | 44,704 / 2,526 | ¥0.014400 | **¥0.0133** |

- **本地 GPU 电费（估算）**：RTX 4060 Laptop 满载约 115W，1 小时会议占用 9–17 分钟（0.15–0.28h），耗电约 **0.017–0.032 kWh**，按 ¥0.6–1.0/kWh 计 **≈¥0.010–¥0.032 / 小时**（不含硬件折旧）。
- **合计可变成本（本地 GPU + LLM 纪要）**：约 **¥0.02–¥0.06 / 小时会议**；单次跨会议 AI 问答约 **¥0.0016–¥0.0032 / 题**（基于 Benchmark V3 24 题实测）。若迁至云端按量 GPU 实例（假设 ¥2–4 / GPU 小时），按 15 分钟计算算力成本约 **¥0.5–¥1.0 / 小时会议**。

## 5. 复现命令

```powershell
# 运行本报告完整实验（需运行中 8090 API、GPU Worker 及 Docker 容器）
.\.venv-rag\Scripts\python.exe -X utf8 -B scripts/run_stage3_perf.py .tmp/stage3-perf

# 可选：启动 Prometheus + Grafana 可视化栈
docker compose -f deploy/observability/docker-compose.observability.yml up -d

# 可选：使用 Locust 运行 100 并发压测
locust -f scripts/loadtest_locust.py --host http://127.0.0.1:8090 --headless -u 100 -r 20 -t 30s
```

全量自动化回归：`tests/evaluation` **33/33**、`tests/rag` **177/177**（合计 **210/210 通过**）。实验结束后 Redis / Milvus / MySQL 三容器均已恢复 `healthy`，正式 8090 API 返回 HTTP 200，临时测试账号已停用，显存探针临时会议已删除。
