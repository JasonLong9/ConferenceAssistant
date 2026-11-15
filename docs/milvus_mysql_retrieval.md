# ConferenceAssistant 混合检索与数据库验证

FastAPI 的 `POST /api/agent/ask` 使用服务启动时选定的检索模式。混合模式从当前可见的会议版本分别取向量和 BM25 候选，用 RRF 融合排名。精排模式再对前列候选运行本地 BGE ONNX Reranker。应用从元数据库读取出处字段，并继续使用 LangGraph 的证据检查、引用校验与拒答。

Milvus 存储向量及其快照标识。真实 API 使用 MySQL 保存会议、引用原文与元数据、任务、录音会话、分片和待索引队列。API 与 worker 要使用相同的 MySQL 数据库及共享的处理文件目录。SQLite 兼容模式用于旧工具和离线测试。切换数据库前应先处理原任务库中的未完成任务。

## 本机启动

使用 Python 3.12 和已经准备好的本地 BGE 模型。Windows 单进程演示用 `requirements-rag-milvus-lite.txt`。连接 Milvus Standalone 用 `requirements-rag-databases.txt`。

PowerShell 示例。先创建一个空的 MySQL 8 数据库，字符集为 `utf8mb4`，用具备建表及读写权限的账户连接。将 DSN 配到当前进程环境，在另一终端启动 worker 时使用同样的 DSN。模型配置继续使用现有的 DeepSeek 或私有模型配置。

```powershell
python -m pip install -r requirements-rag-milvus-lite.txt
$env:CONFERENCE_MYSQL_DSN = 'mysql://user:password@127.0.0.1:3306/conference'
python scripts/run_agent_api.py --data-dir .rag-milvus --milvus-uri .rag-milvus.db --milvus-namespace conference-local --retrieval rerank --reranker-model .rag-reranker-model/bge-reranker-base
```

另一终端执行 `python scripts/run_processing_worker.py`。打开 `http://127.0.0.1:8090/api/agent`，上传文本或音视频，等索引就绪后提问。Milvus 数据目录和 namespace 要保持配对。已有 Chroma 目录应继续用原配置打开，迁移到 Milvus 使用新目录和新 namespace，重新入库。

Milvus Lite 的 URI 是本地 `.db` 路径，适用于单 API 进程。Standalone 的 URI 改为服务地址，例如 `http://127.0.0.1:19530`，如需认证则设置 `CONFERENCE_MILVUS_TOKEN`。

### 本地 MySQL 与已有数据

`deploy/mysql/compose.yaml` 可在本机启动 MySQL。设置 `CONFERENCE_MYSQL_DATA_DIR`、`CONFERENCE_MYSQL_PASSWORD`、`CONFERENCE_MYSQL_ROOT_PASSWORD` 后，执行 `docker compose -p conferenceassistant-mysql -f deploy/mysql/compose.yaml up -d --wait`。默认宿主端口为 33318。将连接配置放在本地 `.env` 中，API 与 worker 共用该配置。

```powershell
python scripts/migrate_meeting_metadata.py --sqlite .rag-real/chunks.sqlite3 --data-dir .rag-milvus --milvus-uri http://127.0.0.1:19530 --milvus-namespace conference-local
```

迁移应在 API 停止时执行。脚本只读打开旧 SQLite，将已发布版本重新写入 MySQL 和 Milvus，保留 chunk ID、说话人和时间。失败可重跑。同一会议已存在不同版本时脚本停止。会议分页索引的真实 MySQL 验证见 `scripts/verify_mysql_meetings.py`。

### 会议问答权限

设置 `CONFERENCE_JWT_SECRET`（至少 32 字节的随机密钥）启用 JWT 和 MySQL RBAC。用 `python scripts/setup_auth_admin.py admin` 交互式创建管理员，然后在页面登录或调用 `POST /api/auth/login`。Access token 默认 15 分钟有效，校验签名、签发方、接收方和过期时间。登出、改密码和禁用账号会使旧 token 失效。浏览器只在当前页面内存持有 JWT。

管理员通过 `PUT /api/auth/roles/{role}` 管理自定义角色权限，通过 `PUT /api/auth/users/{username}` 设置账号密码、角色与会议授权，通过 `DELETE /api/auth/users/{username}` 禁用账号。内置角色为管理员、操作员和会议读者。普通读者只能查询授权会议，授权集合也参与 Redis 缓存键。管理员和操作员具备全局会议及任务访问，只有管理员具备内置用户与角色管理权限。

合成数据联调使用独立空的 MySQL 数据库和 `scripts/verify_rag_api.py --jwt`。它验证登录、错误密码、无效或过期 token、角色变更、会议越权和登出失效。

旧版演示可使用 `CONFERENCE_ACCESS_TOKENS_FILE`。文件键为 Bearer token，值为允许查询的会议 ID 数组，管理员为 `null`。配置 JWT 密钥时优先使用 JWT。

### 页面、进度与音频演示

在 `frontend` 中执行 `npm ci` 和 `npm run build`，再启动 API 与 worker。访问 `/api/agent` 会进入 React、TypeScript 和 Ant Design 页面。页面使用带 Bearer 凭证的 SSE 读取处理进度，等向量索引就绪后可提问并展开原文、说话人和时间区间。普通会议 token 仅用于问答，上传和进度需要管理员 token。

本机 Redis 用 `docker compose -p conferenceassistant-redis -f deploy/redis/compose.yaml up -d --wait` 启动。安装 `requirements-rag-redis.txt` 后设定 `CONFERENCE_REDIS_URL=redis://127.0.0.1:6381/0`。缓存存储向量候选，TTL 回收旧语料版本的键。

音频 worker 依赖 FFmpeg、FFprobe、`requirements-rag-audio.txt`、本机 Whisper 权重和 WeSpeaker ONNX。设置 `CONFERENCE_ASR_MODEL_DIR` 与 `CONFERENCE_SPEAKER_MODEL`。处理链将音频解码为单声道 PCM，用 Whisper 对齐时间，再通过 WeSpeaker 嵌入进行会内聚类。说话人标签是会内匿名编号。短片段可能标记为 Unknown。重叠讲话、真实会议的说话人准确率和跨会议身份未作测量。

本地联调脚本可设置 `CONFERENCE_REDIS_TEST_URL` 与 `CONFERENCE_MYSQL_TEST_DSN`，用 `--audio-file` 上传无私人数据的双人测试 WAV。使用 `--real-model` 才调用外部模型。

可用仓库中的合成录音复跑。先配置本地 Whisper、WeSpeaker、FFmpeg 和 BGE，再将 `CONFERENCE_MYSQL_TEST_DSN` 指向空测试库，`CONFERENCE_REDIS_TEST_URL` 指向测试 Redis。`--jwt` 会在测试库创建临时测试用户。

```powershell
python scripts/verify_rag_api.py --milvus-uri http://127.0.0.1:19530 --reranker-model .rag-reranker-model/bge-reranker-base --audio-file tests/rag/fixtures/synthetic-release-two-speakers.wav --jwt
```

该 WAV 由 Windows 系统音色 David、Zira 分别朗读两段合成会议内容，拼接后约 16 秒。确定性模型联调通过，覆盖双说话人、入库、SSE 终态、引用及拒答。回答引用 `Speaker_1` 的 0.00–5.50 秒原文，其中含有 “The release is on Friday.”。追加 `--real-model` 使用配置的 DeepSeek 复跑，需要可用的 API 凭据和余额。最近的双人联调中，真实模型在证据检查阶段返回 HTTP 402。

本机 Standalone 使用 `deploy/milvus/compose.yaml`。数据目录可指定在 D 盘。Docker 镜像本身由 Docker Desktop 的磁盘位置设置管理。

```powershell
$env:CONFERENCE_MILVUS_DATA_DIR = 'D:/ConferenceAssistant-MilvusData'
New-Item -ItemType Directory -Force $env:CONFERENCE_MILVUS_DATA_DIR | Out-Null
docker compose -p conferenceassistant-milvus -f deploy/milvus/compose.yaml up -d --wait
python scripts/verify_rag_api.py --milvus-uri http://127.0.0.1:19530 --reranker-model .rag-reranker-model/bge-reranker-base
```

复跑 Standalone 排序指标时，向下面的评测命令传入 `--milvus-uri http://127.0.0.1:19530`。API 验证加上 `--real-model` 会将合成文本发给配置的 DeepSeek API，默认使用确定性模型替身。

## 复跑

以下命令使用项目原有语料及标注，输出到指定新文件。标注文件为开发集，指标仅统计可回答问题。分数只代表这组数据和配置。

```powershell
python -m evaluation.service_run --milvus-uri lite --corpus eval_data/stage_two_v1 --questions annotations/stage_two_v1/questions.ai_proposed.jsonl --reranker-model .rag-reranker-model/bge-reranker-base --output retrieval-results.json
python scripts/verify_rag_api.py --reranker-model .rag-reranker-model/bge-reranker-base
```

`verify_rag_api.py` 用合成文本和确定性的模型替身检查上传、任务处理、后台入库、问答引用和拒答，向量及精排模型是真实本地模型。设置 `CONFERENCE_MYSQL_TEST_DSN` 后会将合成任务写入该测试库。

在另一个**空**测试数据库设置 `CONFERENCE_MYSQL_TEST_DSN` 后执行 `python scripts/verify_mysql_tasks.py --output mysql-plans.json`。脚本会写入合成任务，验证并发提交的幂等性、任务流程和游标分页，再用相同查询比较禁用索引与正常索引的 `EXPLAIN`。

## 检索并发和任务进度流

MySQL 检索可以并行执行。向量候选使用单条 `IN` 查询批量读取片段，并检查片段的发布版本。检索开始和返回前核对可见版本，遇到发布切换时重试一次。BM25 按可见版本组合缓存，单进程最多保留 8 个范围，每个范围最多缓存 5,000 个片段。同一范围的并发冷查询共用一次索引构建。SQLite 继续通过进程内锁保护共享连接。

本机使用 MySQL、Redis 和 Milvus Standalone 做修复前后对照。语料为 4 个会议共 400 个合成片段，每轮交替执行 40 次不同的混合检索，预热 BM25，Redis 查询从冷键开始，向量用 HashEmbedding。取三轮各自统计量的中位数，4 并发下整批耗时从 9.56 秒降到 0.48 秒，单请求 p95 从 1,103 ms 降到 67 ms。每个查询的前 10 个片段及顺序一致。该测量只覆盖本地检索链路。

JWT 登录按 60 秒滑动窗口限制尝试次数。每个 API 进程最多接受 120 次，同一来源最多 20 次，同一来源和用户名组合最多 5 次。每个进程同时最多执行 4 次密码校验，超限返回 `429` 和 `Retry-After`。来源取服务器解析的客户端地址。多个 API 进程分别计数。

JWT 任务进度流建连后每约 5 秒复验令牌、账号状态和当前角色权限。过期、退出、禁用账号或移除权限会使服务端发送 `auth-expired` 并关闭进度流，检测延迟还包含数据库和调度耗时。

## 本机验证结果

Milvus Lite 3.2.2，BGE ONNX 向量和 BGE ONNX Reranker。10 道开发集问题中 9 道参与排序指标计算。拒答另由合成 API 测试验证。

| 检索模式 | Recall@2 | MRR@3 |
| --- | ---: | ---: |
| 纯向量 | 0.6111 | 0.7222 |
| BM25 | 0.7778 | 0.7778 |
| 向量 + BM25 + RRF | 0.8889 | 0.7593 |
| RRF + Reranker | 0.8889 | 0.8704 |

MySQL 8.0.26，在 12,000 条合成任务上验证。按会议分页采用 `tasks_meeting_page`，本机查询中位数从 3.51 ms 到 0.46 ms。按会议和状态分页采用 `tasks_meeting_status_page`，从 3.83 ms 到 0.50 ms。基线用 `IGNORE INDEX`，两次查询返回相同结果。这组数据只描述本机基准。

会议列表同样在 MySQL 8.0.26 上验证，样本为 12,000 条合成会议。首页和游标页均采用 `meetings_visible_page (visible, updated_at DESC, meeting_id DESC)`。禁用索引与启用索引的结果一致。首页的本机中位数为 10.51 ms 与 0.48 ms，游标页为 11.76 ms 与 0.44 ms。另使用合成转写验证了迁移可重跑，且说话人和时间范围保留。原始报告在 `integration_runs/retrieval_mysql_20261113/mysql-meetings-validation.json`。

早期对照的 0.9259 保留于 `eval_runs/stage_two_v1/comparison/comparison.json`。该实现缺失向量候选 rank，导致向量通道未参与 RRF 加分，0.9259 与 BM25 相同。正确的双路 RRF 和精排结果见上表及 `service-eval-mysql-milvus.json`。详细原因见 [离线精排审计](offline_reranker.md)。

按 task_id 查一条任务使用 MySQL 主键。联合索引用于会议列表与按会议、状态筛选的任务分页。音频 worker 使用共享本地文件和单机进程锁，续期与任务写入所有权有回归测试。多主机 worker 属于另一种部署方式。

Docker 中的 Milvus Standalone 2.6.4 已使用 PyMilvus 2.6.4 通过入库、检索和 API 联调，四种模式在这组数据上的排序指标与上表相同。API 联调使用真实 MySQL、BGE 向量和精排模型，生成与证据判断使用确定性模型替身。DeepSeek 账号充值后，使用真实模型重跑合成文本测试通过，验证了有证据时引用与证据不足时拒答。见 [联调记录](../integration_runs/retrieval_mysql_20261113/deepseek-standalone-smoke.md)。
