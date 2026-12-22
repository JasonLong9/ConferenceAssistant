# 会议助手部署指南（8090）

本指南对应 React 工作台、FastAPI 和独立处理 Worker。数据库使用 MySQL、Milvus，并可选 Redis 候选缓存。建议本地开发时绑定回环地址。

## 1. 环境与依赖

可从仓库源代码构建，也可在 GitHub Actions 的成功 main 工作流中下载 `conferenceassistant-runtime`，核对 ZIP 文件附带的 SHA256 后解压到新目录，并在该目录配置本机 `.env`。已有的持久数据目录应保留。

```powershell
$archive = Get-ChildItem -File -Filter 'conferenceassistant-runtime-*.zip' | Select-Object -First 1
$expected = ((Get-Content -LiteralPath "$($archive.FullName).sha256") -split '\s+')[0]
if ((Get-FileHash -LiteralPath $archive.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) { throw '运行包校验失败' }
Expand-Archive -LiteralPath $archive.FullName -DestinationPath .\conferenceassistant-runtime
```

在下载目录执行，校验通过后将包解压到 `conferenceassistant-runtime` 新目录。运行包的 `frontend/dist` 已构建完成，可直接提供页面。

- Python 3.12、Docker Compose v2；从源代码构建前端时需要 Node.js 22
- FFmpeg 与 FFprobe 已加入 PATH
- 中文 ASR 建议使用支持 CUDA 的 NVIDIA GPU；在 CPU 上也可运行，耗时因设备而异
- 本机计划使用的模型文件及足够的存储空间

从项目根目录执行，Windows PowerShell 示例如下。

```powershell
python -m venv .venv-rag
.\.venv-rag\Scripts\python.exe -m pip install -r requirements-rag-databases.txt -r requirements-rag-audio.txt -r requirements-rag-redis.txt python-dotenv requests
ffmpeg -version
ffprobe -version
```

准备 faster-whisper Large-v3 的 CTranslate2 权重目录（含 `model.bin`），设置 `CONFERENCE_ASR_MODEL_DIR`。SenseVoice、WeSpeaker 和 Pyannote ONNX 配置可选，相关文件见 [处理流程文档](processing_pipeline.md)。配置时请使用实际本机模型路径。

模型下载应在联网准备阶段显式完成。

```powershell
.\.venv-rag\Scripts\python.exe -c "from huggingface_hub import hf_hub_download; hf_hub_download('Xenova/bge-small-zh-v1.5','onnx/model_quantized.onnx'); hf_hub_download('Xenova/bge-small-zh-v1.5','tokenizer.json')"
.\.venv-rag\Scripts\python.exe scripts/prepare_reranker_model.py
```

后端启动时 BGE 和精排使用已有本机权重。仓库不包含完整模型文件。

## 2. 本机配置

新环境复制 `.env.example` 到 `.env`，已有 `.env` 可直接补充缺项。下列字段需要本机配置，示例不包含实际凭据。

| 配置 | 用途 |
| --- | --- |
| `CONFERENCE_MODEL_MODE=xing` | 硅基流动 Xing4.1-Preview |
| `SILICONFLOW_API_KEY` | 模型服务密钥 |
| `CONFERENCE_AI_MINUTES=1` | 自动生成会议纪要 |
| `CONFERENCE_MYSQL_DATA_DIR`、`CONFERENCE_MILVUS_DATA_DIR` | 两个持久数据库的宿主机绝对目录 |
| `CONFERENCE_MYSQL_PASSWORD`、`CONFERENCE_MYSQL_ROOT_PASSWORD` | 分别设置应用账户及管理员密码 |
| `CONFERENCE_MYSQL_DSN` | 格式为 `mysql://conference:<URL编码后的应用密码>@127.0.0.1:33318/conference` |
| `CONFERENCE_MILVUS_URI` | 默认 `http://127.0.0.1:19530` |
| `CONFERENCE_MILVUS_NAMESPACE` | 当前数据目录对应的稳定命名空间 |
| `CONFERENCE_JWT_SECRET` | 本机生成的至少32字节随机密钥 |
| `CONFERENCE_REDIS_URL` | 默认 `redis://127.0.0.1:6381/0`，留空禁用缓存 |
| `CONFERENCE_RERANKER_MODEL` | 默认 `.rag-reranker-model/bge-reranker-base` |
| `CONFERENCE_RETRIEVAL_MODE` | 可选 `vector`、`bm25`、`hybrid`、`rerank` 或 `adaptive`，显式启动参数优先 |
| `CONFERENCE_RERANKER_THREADS` | 精排 CPU 线程数，默认至多4（本机对照验证比2线程更快） |
| `CONFERENCE_ASR_LANGUAGE` | 中文会可设 `zh`，留空自动检测 |
| `CONFERENCE_ASR_HOTWORDS` | 可选的本机领域术语、机构和姓名词表，不超过600字符 |
| `CONFERENCE_ASR_BATCH_SIZE` | 默认4，范围1–16，显存不足时自动降批 |

领域词表应来自已知参会人员、议程或业务术语。测试或部署时不要把人工逐字稿作为词表输入。词表会影响解码候选，需要实测确认误识别和幻觉风险。SenseVoice 的独立复核保持原有否定和表决结果约束。

修改领域词表、语言或批量配置后，应重启 API 与 Worker，再向同一会议重新上传音频。处理配置参与上传去重标识，因此产生新的处理版本；同配置重复上传仍具备幂等性。

## 3. 启动数据库和应用

在项目根执行。

```powershell
docker compose -p conferenceassistant-mysql -f deploy/mysql/compose.yaml up -d --wait
docker compose -p conferenceassistant-milvus -f deploy/milvus/compose.yaml up -d --wait
docker compose -p conferenceassistant-redis -f deploy/redis/compose.yaml up -d --wait

.\.venv-rag\Scripts\python.exe scripts/setup_auth_admin.py admin
Set-Location frontend
npm ci
npm run build
Set-Location ..
```

使用运行包时，执行创建管理员和数据库命令即可，前端构建步骤可省略。管理员创建命令会交互输入密码。API 和 Worker 分别在两个终端中运行，二者读取同一份本机 `.env` 并共享处理文件目录。

```powershell
# 终端 A
.\.venv-rag\Scripts\python.exe scripts/run_agent_api.py --data-dir .rag-milvus --retrieval adaptive --host 127.0.0.1 --port 8090

# 终端 B
.\.venv-rag\Scripts\python.exe scripts/run_processing_worker.py
```

访问 [http://127.0.0.1:8090/app/](http://127.0.0.1:8090/app/) 并使用上述本机账号登录。生产 API 需要实际的 MySQL DSN 和 Milvus URI。
推荐使用 adaptive 按证据充分性扩大检索范围和启用本机 ONNX 精排。固定 hybrid 和 rerank 可用于对照实验。未配置精排模型时 adaptive 扩大混合检索范围。

健康核验包括三个 Docker 容器的 healthcheck、网页 HTTP 200、登录、上传一段测试音频，直到处理成功且索引就绪，再检查问答原文和录音定位。服务可通过各终端的 Ctrl+C 正常停止。重启前应检查任务进度，避免影响正在执行的会议。

## 4. 监控与自动化

- 授权全局任务读取账号可通过 `GET /api/agent/metrics` 获取 API 进程累计真实模型请求数、已报告的输入/输出及缓存令牌、模型请求累计耗时。音频任务结果还保存 Worker 的转写、复核、声纹与纪要耗时和模型使用量。
- 模型用量按供应商公布的计费单价估算，并注意缓存折扣与促销期限。未返回 usage 的请求无法准确核算。
- GitHub Actions 对后端、前端和确定性 API 的真实浏览器冒烟测试执行自动验证，并上传前端构建产物。main 的持续交付作业依赖两项验证成功，下载本次验证的前端制品并打包后端、部署配置及配置模板，发布完整 ZIP、文件清单与 SHA256 校验值。模型、真实密钥、会议录音和持久数据库由部署环境提供。服务器上的更新由部署人员结合当前数据与服务状态执行。CI 不运行个人录音或调用个人模型密钥。

生产环境的 MySQL、Milvus、Redis 健康状态和持久目录应单独验证。较详细的数据库迁移、授权与缓存实验见 [混合检索与数据库验证](milvus_mysql_retrieval.md)。P1 性能与检索对照见 [评测报告](p1_evaluation.md)。
