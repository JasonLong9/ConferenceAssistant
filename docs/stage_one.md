# 阶段一：独立会议 RAG

补充验收已执行真实音频片段、首次引用错配回归及有限旧入口冒烟，最新范围与限制见 [补充验收](stage_one_followup.md)。下文首轮验证记录保留为历史记录，不代表最终补充验收状态。

新增 `meeting_rag/`，不导入或修改旧音频、声纹、FastAPI 和旧问答模块。SQLite 保存原文和来源，Chroma 保存向量；命令行提供入库、查询、摘录回答、可选 DeepSeek 回答和删除。

## 安装与运行

本次验证环境是 Windows / Python 3.12 / Chroma 1.5.5。独立环境避免影响旧管线：

```powershell
py -3.12 -m venv .venv-rag
.\.venv-rag\Scripts\python.exe -m pip install -r requirements-rag.lock.txt
.\.venv-rag\Scripts\python.exe -m unittest discover -s tests/rag -v
.\.venv-rag\Scripts\python.exe -m scripts.demo_stage_one --embedding bge-onnx
```

演示会读取 `output/会议纪要_20250711_134939.md` 与 `output/会议纪要_20250711_154238.md`，重复入库验证幂等性，执行单会议及全局检索，并将原文摘录与结构化出处写入 `docs/stage_one_demo.json`。这些 output 文件被原仓库忽略，其他机器需要自行准备相同文件或自己的资料。

默认 `bge-onnx` 使用 `Xenova/bge-small-zh-v1.5` 的 CPU 量化 ONNX 转换（CLS pooling / L2 normalization），首次使用需要下载模型。`--embedding hash` 是无需模型下载的字符 n-gram 向量测试基线，不能当作语义检索效果。两种 embedding 必须使用不同 `--data-dir`，SQLite 会拒绝在同一目录混用。

如需使用原始 `BAAI/bge-small-zh-v1.5` 的 sentence-transformers 适配器，安装 `requirements-rag-semantic.txt`，指定 `--embedding bge` 和独立数据目录；此可选适配器不属于已验证的模型运行记录。

```powershell
.\.venv-rag\Scripts\python.exe -m meeting_rag ingest --meeting-id health-01 --meeting-name "健康研讨会" --minutes "output\会议纪要_20250711_134939.md"
.\.venv-rag\Scripts\python.exe -m meeting_rag search "会议结论和行动项" --meeting-id health-01 --top-k 3
.\.venv-rag\Scripts\python.exe -m meeting_rag ask "会议结论和行动项" --meeting-id health-01 --top-k 3
.\.venv-rag\Scripts\python.exe -m meeting_rag delete --meeting-id health-01
```

`ask` 默认返回检索原文摘录，明确标记 `mode=extractive`，不假装做过证据充分性判断。设置进程环境变量 `DEEPSEEK_API_KEY` 后可加 `--llm`，仅将本次检索原文交给模型，校验 `[S1]` 等引用编号，再从 SQLite 生成 `sources`。CLI 不自动读取 `.env`。LLM 适配器有 60 秒超时，API 错误直接暴露；异步重试与有界证据工作流属于后续阶段。已实际调用 DeepSeek，结果见 `stage_one_llm_demo.json`。首轮宽泛问题出现合法引用编号对应错误片段，已记录为失败案例；合法编号不能替代语义支持检查。最终演示采用更具体的问题，不据此宣称引用准确率或泛化效果。

## 数据契约与时间边界

现有 `speaker_identification.py`、`speaker_identification_new.py` 中 `SpeakerSegment` 字段为 `speaker_id/start_time/end_time/text/confidence`。builder 接受相同字段的对象或字典，不需导入 torch。按开始时间排序，以说话人切换、文本上限和停顿切分；完整保留单个超长 segment。空文本跳过，负数、反向、NaN 和无穷时间拒绝。重叠片段允许，结束时间倒退时另起 chunk，使每个 chunk 的首尾真实边界覆盖全部内容。

CLI 的 `--segments` 接受 JSON 数组或带 `segments` / `speaker_segments` 数组的对象，每项必须含上述四个来源字段。可同时传 `--minutes`。例如：

```json
[{"speaker_id":"Speaker_1","start_time":0.0,"end_time":4.2,"text":"预算确定为十万元","confidence":0.9}]
```

`output/测试会议_处理结果.json` 的 `diarization_results` 仅有 speaker/start/end；其 `transcript` 明确说明没有可用转写，只展示切换时间。`测试会议_发言人分离.json` 同样没有发言文本。因此导入器拒绝将其伪装成 transcript。演示使用纪要，`speaker_id/start_time/end_time` 为 null；写 Chroma metadata 时省略这些字段。纪要本身也可能含转录或摘要错误，演示不代表事实核验。

## 入库生命周期与恢复

内容、规范化 segment、会议名、builder 版本、长度和停顿参数共同生成确定性 source_version；chunk ID 包含会议、来源类型、版本、序号的哈希。一次调用导入一个完整会议版本。改名或任一来源变化都会生成新版本；纪要和转录共享整场会议快照，更新时要一起重新传入，缺失部分视为删除。

SQLite `meetings` 记录 ready_version、pending_version、indexing/ready/failed/deleting、错误类型及更新时间。新 chunk 先进入 SQLite，再分批 upsert Chroma，核对实际 ID 并进行最小查询后才切换 ready_version。检索仅允许 SQLite 的 ready 快照；失败暂存版本不可见，旧 ready 保留。同版本重入幂等，不同 payload 冒用版本会拒绝。清理先删向量再删 SQLite，失败后重入可重试清理。删除先取消可见性，再清理两边；失败后可重试 delete。

版本替换通过 `ingest_chunks` 完成，删除通过 `delete_meeting` 完成。一个服务实例内用锁串行保护共享连接和入库/查询；当前面向单进程单写入者，多进程同时写同一数据目录不在本阶段支持范围内。若磁盘索引被外部删除或破坏，需用原始输入重新入库。

统一检索结果包括 chunk 全字段、`score`、`score_type=cosine_distance` 和 `retrieval_method=vector`；距离越小越近，不代表答案可信概率。`answer` 返回结构化 sources，元数据来自 SQLite。编号校验只能验证来源存在，不能证明模型每句话受证据支持；语义引用忠实度和证据不足处理属于后续工作流与评测。

## 验证记录

Python 3.12 隔离环境中 9/9 单元测试通过，`pip check` 通过。BGE ONNX 实测两份已有纪要各 3 个 chunk，共 6 个；重复入库和会议过滤检查通过。`stage_one_demo.json` 为离线摘录演示，`stage_one_llm_demo.json` 为真实 DeepSeek 调用。保留 `stage_one_llm_initial.json` 记录首轮引用不支持结论的失败案例，待阶段三处理。

基础测试覆盖真实 segment 边界、长段、不合法时间、稳定版本、空纪要字段、拒绝无文本时间轴、真实 Chroma 入库与查询、幂等、替换清理、重启读取、会议过滤、全局查询、删除、写入后失败恢复、版本冲突和引用编号校验。测试使用 hash embedding 以便离线稳定运行，并非伪造 Chroma 后端。

测试因 Windows 下 Chroma 原生文件句柄会保留临时数据目录，目录由操作系统临时目录管理。运行范围限 `tests/rag`，避免原项目散落的在线 API / 大模型脚本在测试收集时触发重任务。旧音频链路代码未修改，此次没有重新运行音频模型，也没有声称完成阶段二检索质量评测。
