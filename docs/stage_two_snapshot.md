# 阶段二 A：冻结评测语料

本轮仅导出语料、记录来源与配置指纹、验证一致性。没有生成问题、人工标签、检索指标、BM25、RRF 或 Reranker；没有重建任何索引，也没有下载模型或安装依赖。人工检查通过前不进入 B/C。

## 产物与运行

`eval_data/stage_two_v1/manifest.json` 保存清单及 provenance，`chunks.jsonl` 保存 9 条原始完整行。两个正式源为 `.rag-data`、`.rag-real`，共有三个会议 ID，6 条 minutes、3 条 transcript；`.rag-demo` 被明确排除。

```powershell
.\.venv-rag\Scripts\python.exe -B -m unittest discover -s tests/corpus -v
.\.venv-rag\Scripts\python.exe -B -m scripts.prepare_eval_corpus --source .rag-data --source .rag-real --out eval_data/stage_two_v1
```

重复执行第二条命令：重新验证源数据与 Chroma，要求两个输出文件逐字节一致；若已有快照不同则报错，不覆盖。`--source` 使用 append，两个目录均进入处理，缺失、重复或额外源均拒绝。该工具有意限定为 stage_two_v1 的 3 个 ID / 9 个 chunk，实际数量变化会报告预期与实际并中止；后续语料版本应单独设计，不能静默放宽约束。

## 有效版本与一致性

SQLite 仅用 `mode=ro` 打开并显式关闭。先取会议非空 ready_version，再以 meeting_id + snapshot 选择 chunk；并非仅查询 status=ready。失败的新入库仍可保留旧 ready，旧版本及 indexing 暂存内容不会纳入。

不调用 `RagService` 或 `ChromaIndex` 构造器；它们可能创建或更新源数据。源 Chroma 目录先复制到系统临时目录，子进程在副本上用公开 `PersistentClient.get_collection` / `collection.get` 读取数据，退出后关闭原生文件句柄并清理副本。代码没有查询 Chroma 内部 SQLite。

逐个有效 snapshot 检查精确 ID 集合、完整 document、全部 MeetingChunk 元数据及 snapshot，并记录公开 API 返回的 collection configuration、512 维、cosine。缺失或多余向量、内容或元数据差异会报告具体 ID/字段/值并失败。跨源 ID 重复（包括完全相同行）均拒绝，内容或关键元数据冲突会列出冲突字段。没有修改或重新生成 chunk ID，也没有调用 Builder 重新切分。

输出保留所有源 chunk 行字段，包括 snapshot、created_at；可选 speaker/time 原样为 null，未把缺失 confidence 等信息补造为字段。原始 segment 与 ASR 指标未存在 chunk 表中，限制已记入 manifest。

两个源目录内每个文件和阶段一两份冻结案例均做导出前后 SHA256 比对，任何变化都会中止发布。manifest 记录源文件指纹及冻结案例指纹。应在源库无人写入时执行；检测到并发修改会失败，不自动重试或接受混合版本。验证成功前只在内存/临时目录准备数据，最后在输出父目录暂存并重命名发布。

## 指纹与缺失信息

corpus fingerprint 使用稳定的 canonical JSON。内容为完整导出行、会议版本、embedding 标识、当前本地缓存模型 provenance、当前 adapter 配置和实际 collection 配置。源库已有 created_at 原样保留并纳入指纹；不新增生成时间，不将绝对路径、Git 可用性或生成时间纳入语料指纹。JSONL 按 meeting_id、source_type、chunk_index、chunk_id 排序。manifest 另存 JSONL 文件哈希、每会议内容指纹及生成代码文件哈希。

只扫描当前模型缓存，不调用 Hugging Face 下载接口或初始化模型。发现缓存 revision `75c43b069aac4d136ba6bc1122f995fedcfd2781`，记录模型和 tokenizer 实际 SHA256。但历史建索引时未保存 revision / 模型文件哈希，故明确标为 unknown，不能用当前缓存文件证明当时必定使用相同文件。

分块参数来自已有脚本：纪要 max_chars=500、真实转录 max_chars=300，max_pause_seconds=3，当前 Builder 版本 segment-builder-v1。SQLite 没有持久化权威入库参数，manifest 将这些值列为脚本报告值并标明缺失。第二份纪要未在现有回答报告中找到匹配 source_version，也明确记录为 false，不假称已从历史入库记录证实。

代码使用实际文件哈希标识，包括未提交内容；若 PATH 中没有 Git，git_commit 为 null，代码指纹仍完整。两份纪要主题相近、是否独立会议尚未核实；真实转录只有 60 秒且有 Unknown 说话人。该快照支持后续标注与工程验证，不足以宣称跨会议检索质量。

## 本次验证记录

首轮测试暴露 Windows 下 SQLite 连接未关闭导致临时目录清理失败，已修复连接生命周期后重跑：12/12 快照测试通过。测试覆盖双源 CLI、旧版本排除、旧 ready 在 failed 状态仍有效、完整文本/null 保留、数量变化停止、重复 ID/字段冲突、公开 API 差异报告、源/冻结案例修改检测、重复导出和拒绝覆盖不同产物。

最终真实导出后原命令再次运行成功，manifest.json 与 chunks.jsonl 均逐字节相同；两个源及冻结案例前后哈希一致。测试中的人工构造数据库只用于边界行为验证，不作为会议语料或人工检索标签。

待人工检查：manifest 的 provenance 缺口是否接受、9 条 chunk 是否适合标注、两份纪要是否应视为独立会议。检查前保持当前冻结结果，不推进下一阶段。
