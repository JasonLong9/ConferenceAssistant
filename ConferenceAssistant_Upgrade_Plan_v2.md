# ConferenceAssistant 升级方案 v2.0

> **目标：** 将现有的会议转录、说话人识别和纪要生成原型，升级为一个可追溯、可评测的会议知识检索应用。重点展示 AI 应用工程能力，而不是试图在产品功能上超过腾讯会议。
>
> **执行原则：** 先跑通端到端最小链路，再以评测结果驱动优化；避免为了“用上技术”而堆叠框架。文中示例指标、阈值和目录都是初始设计，不是已实现成果。

---

## 0. 本版相对上一版的关键修正

1. **区分 Hit@K 与 Recall@K。** Top-K 命中任意一个正确 chunk 是 Hit@K；召回的相关 chunk 占全部标注相关 chunk 的比例才是 Recall@K。
2. **切分时保存真实时间范围。** 每个 chunk 的时间范围来自其包含的原始 `SpeakerSegment`，不能把一段超长发言切成多个文本 chunk 后，误称每个 chunk 都有精确的句子级时间戳。
3. **评测检索和评测答案分开。** 离线检索评测使用 ground-truth `chunk_id`；拒答、答案正确性和引用正确性必须在真正运行工作流后评测，不能用 Chroma 的距离阈值代替。
4. **BM25 和向量检索返回相同的数据结构。** 两者应用相同的会议范围过滤；RRF 用 `chunk_id` 去重，不混合原始分数与 RRF 分数。
5. **BM25 有明确的重建策略。** 单机 MVP 可以在 SQLite 保存 chunk 原文和元数据，服务启动时重建内存 BM25；不要假设它会像 Chroma 一样自动持久化。
6. **应用程序负责生成可信引用。** LLM 可以引用检索结果编号，例如 `[S1]`，但会议名、说话人和时间应从真实 chunk 元数据生成并校验，不能完全依赖模型自由输出。
7. **LangGraph 采用有界工作流。** 对空检索、证据不足、查询改写无效、模型输出解析失败分别设置处理方式，并检测重复查询，避免无意义循环。
8. **不提前填写效果数字。** Recall、MRR、准确率、延迟和成本全部来自真实运行记录；示例中的指标占位符不得当作项目成果。
9. **先做最小模块，不全面重构旧项目。** 旧音频处理链路先保留；新问答链路独立跑通后再通过 FastAPI 接入。

## 1. 项目定位与范围

### 1.1 项目定位

**ConferenceAssistant：可追溯的会议知识检索与问答系统**

它不是“再做一个会议纪要生成器”。项目重点在于：把多场会议中的转录文本和纪要统一整理为可检索资料，并在回答时返回可核验的会议、发言人、原文和时间范围。

### 1.2 当前已知基础

根据现有项目方案中对代码的描述，项目已有以下能力；开始开发前，仍应在本地仓库逐项核对接口和数据格式：

- Whisper / faster-whisper 转录及原始片段时间戳。
- 说话人识别及 `SpeakerSegment(start_time, end_time, speaker_id, text)` 类结构。
- 文本规整、会议纪要生成和 DeepSeek API 调用。
- FastAPI 服务和异步任务处理。
- `output/` 中已有部分会议转录、说话人时间轴和纪要文件。

现有问答的主要短板是：把较长的会议文本直接塞进 Prompt 并截断，导致长会议和多会议检索没有清晰的检索层，也缺少可复现的评测。

### 1.3 MVP 要解决的问题

- 用户可以按会议范围询问，也可以查询多场会议。
- 检索结果保留来源类型、会议 ID、说话人和可用的起止时间。
- 答案能引用检索到的证据；证据不足时明确说明，不虚构来源。
- 可以比较基础向量检索与混合检索的效果。
- 可以定位一次回答失败在切分、检索、证据判断、生成还是引用阶段。

### 1.4 暂时不做

- 多 Agent 自主协作。
- 复杂长期记忆、用户画像和跨会话 Checkpointer。
- 大规模分布式向量数据库或微服务拆分。
- 为了简历展示而提前开发尚无评测依据的 Reranker。
- 承诺比腾讯会议更丰富的会议协作功能。

---

## 2. 目标架构

```mermaid
graph TD
    A[音频上传] --> B[现有转录与说话人识别]
    B --> C[结构化 SpeakerSegment]
    C --> D[结构化分块与元数据]
    E[现有会议纪要] --> F[纪要分块与来源标记]
    D --> G[SQLite 原始 chunk 与元数据]
    F --> G
    D --> H[Chroma 向量索引]
    F --> H
    G --> I[启动时重建 BM25 索引]

    Q[用户问题] --> R[问题范围与类型解析]
    R --> S[向量检索 + BM25 检索]
    H --> S
    I --> S
    S --> T[RRF 融合与去重]
    T --> U[证据充分性检查]
    U -->|证据充分| V[基于证据生成答案]
    U -->|可改写且有预算| W[查询改写]
    W --> S
    U -->|仍不足或达到上限| X[拒答/部分回答]
    V --> Y[引用编号校验]
    Y --> Z[应用层附加会议、发言人和时间来源]
    X --> Z
```

**设计原则：** SQLite 保存原始 chunk 与元数据，作为 BM25 重建和来源核验的数据基线；Chroma 是向量索引；BM25 是可以从 SQLite 重建的检索索引。三个组件之间没有分布式事务，因此入库流程必须有版本、状态和失败恢复策略。

---

## 3. 核心数据模型与时间戳策略

### 3.1 统一 `MeetingChunk`

建议正式代码使用 dataclass 或 Pydantic model 作为内部数据契约。以下是逻辑字段示例：

```python
from dataclasses import dataclass
from typing import Optional, Literal

@dataclass
class MeetingChunk:
    chunk_id: str
    meeting_id: str
    meeting_name: str
    content: str
    source_type: Literal["transcript", "minutes"]
    chunk_index: int
    source_version: str
    speaker_id: Optional[str] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
```

要求：

- `chunk_id` 在同一数据版本内唯一且可重复生成。建议包含 `meeting_id`、`source_type`、`source_version` 和 `chunk_index`，避免重新入库后旧 chunk 残留或互相覆盖。
- `source_version` 应由转录/纪要内容哈希或明确的数据版本生成；切分策略发生变化时也应变更版本。
- `speaker_id`、`start_time`、`end_time` 对纪要 chunk 可以为空。**不要给没有精确时间的纪要填入伪时间戳。** 写入 Chroma metadata 时，对不适用的字段选择省略，而非传 `None`。
- 元数据中保留 `source_type`。不要简单宣称会议纪要“比原文更可信”：纪要可总结决策，但它也可能有摘要错误；若纪要与原始转录冲突，应返回冲突信息或以可核验原始发言说明差异。

### 3.2 正确构建带时间戳的 chunk

当前的风险是：先把同一说话人的所有文本拼接后，再按字符切成多个子片段，但给这些子片段都写入整段发言的起止时间。这样时间戳虽然存在，却不能精确定位。

建议策略：

1. 按 `start_time` 对 `SpeakerSegment` 排序，并校验时间范围合法。
2. 以说话人切换、明显时间间隔和最大文本长度作为分块边界。
3. 仅将原始 segment 逐个累积到 chunk；chunk 的 `start_time` 取第一个 segment 的开始时间，`end_time` 取最后一个 segment 的结束时间。
4. 如果加入下一个 segment 后超出长度阈值，先输出当前 chunk，再开启新 chunk。初始长度可以测试 300/500/800 个中文字符，不要假设 500 必然最好。
5. 如果单个 segment 自身就过长，优先保留它作为略长 chunk，或使用更细粒度的 ASR 时间对齐后再切。单纯按句号切文本无法推导句子的精确开始和结束时间；若不得不切，应标明时间仅是原 segment 的粗粒度范围，不要声称精确到句子。
6. 同一说话人并不代表永远可以合并：跨越较长停顿、不同议题或很长的发言时，也应该拆分。停顿阈值作为可配置参数，通过样本观察来确定。

示意伪代码：

```python
# 重点是保留来源 segment 的时间边界；这是算法示意，需按仓库中的
# SpeakerSegment 字段与排序规则进行适配。
chunks = []
buffer = []
char_count = 0

for seg in sorted(segments, key=lambda s: s.start_time):
    should_flush = bool(buffer) and (
        seg.speaker_id != buffer[-1].speaker_id
        or char_count + len(seg.text) > max_chars
        or seg.start_time - buffer[-1].end_time > max_pause_seconds
    )
    if should_flush:
        chunks.append(make_chunk_from_segments(buffer))
        buffer, char_count = [], 0

    buffer.append(seg)
    char_count += len(seg.text)

if buffer:
    chunks.append(make_chunk_from_segments(buffer))
```

`make_chunk_from_segments()` 必须使用 buffer 中首尾 segment 的真实时间边界，同时保留对应说话人和文本。此伪代码不是完整可运行实现；需增加空文本处理、时间异常、超长单 segment、chunk ID 生成和版本管理。

### 3.3 来源类型与引用策略

| 用户问题 | 首选证据 | 处理原则 |
|---|---|---|
| “谁说了什么 / 谁反对了方案？” | `transcript` | 观点归属必须尽可能由原始发言支撑 |
| “会议最后决定什么？” | `minutes` 可用于定位，转录可用于核验 | 如果纪要与转录不一致，明确说明冲突，不自行抹平 |
| “为什么改变了决定？” | 多个 `transcript` chunk，必要时结合纪要 | 按时间顺序组织论据，区分事实与推断 |
| “这段内容在哪里？” | `transcript` 及其时间戳 | 应由应用层提供可追溯的时间范围 |

---

## 4. 存储与入库生命周期

### 4.1 SQLite 建议表结构

至少保存以下字段：

- `chunk_id`（主键）
- `meeting_id`、`meeting_name`
- `source_type`、`source_version`、`chunk_index`
- `content`
- `speaker_id`、`start_time`、`end_time`（允许为空）
- `created_at`

会议表可记录 `meeting_id`、名称、音频/转录/纪要路径、当前版本、入库状态和更新时间。当前阶段无需为了模式完整而先设计大量表。

### 4.2 入库顺序与失败恢复

建议以“版本”为单位管理索引：

1. 解析并校验转录、纪要和元数据。
2. 生成新的 `source_version` 和 chunk 清单。
3. 先把 chunk 及状态写入 SQLite（如 `indexing`）。
4. 将该版本 chunk 写入 Chroma，并记录实际的 chunk ID 列表。
5. 对新版本做最小查询校验。
6. 校验成功后将会议标为 `ready`，再清理旧版本的向量和 chunk；失败时保留旧的 ready 版本，并记录错误以便重试。
7. 启动时按 SQLite 中的 ready 版本重建 BM25；索引不一致时，允许重建而不是悄悄返回混合的旧数据。

Chroma 提供按自定义 ID 添加/更新和按 metadata 删除数据的能力；应优先使用公开 API，避免不必要地依赖 `_collection` 等内部属性。参考 [Chroma Python API](https://docs.trychroma.com/reference/python) 和 [Chroma 数据写入文档](https://docs.trychroma.com/docs/collections/update-data)。

### 4.3 BM25 持久化策略

MVP 不需要给 BM25 另建复杂存储。SQLite 保存完整 chunk 原文与 metadata，应用启动后从其中读取所有有效 chunk，建立 `BM25Okapi` 索引即可。会议新增、更新或删除后，更新 SQLite / Chroma，再重建内存 BM25，或在数据量增大后再设计增量更新。

注意：当前单机 MVP 可以先对全量 BM25 排序后再按 `meeting_id` 过滤，逻辑正确但数据量大时效率较低；需要扩展时，可对限定会议的候选语料建索引或采用支持过滤的检索系统。向量检索和 BM25 必须对用户请求应用同样的会议范围约束。

---

## 5. RAG 服务与混合检索

### 5.1 先完成纯向量检索基线

第一周只实现：

- `ingest_chunks(chunks)`：入库并返回实际写入数量。
- `search(query, meeting_id=None, top_k=...)`：返回统一检索结果。
- `delete_or_replace_meeting_version(...)`：版本更新时有明确的数据清理机制。

统一结果结构建议如下：

```python
{
    "chunk_id": "...",
    "content": "...",
    "meeting_id": "...",
    "meeting_name": "...",
    "source_type": "transcript",
    "speaker_id": "Speaker_2",
    "start_time": 125.4,
    "end_time": 148.2,
    "score": 0.42,
    "retrieval_method": "vector",
}
```

示例中的时间和分数只是数据格式示意。对于没有精确时间/发言人的纪要结果，应允许对应字段为空，并在序列化时妥善处理。

嵌入模型 `BAAI/bge-small-zh-v1.5` 可以作为中文场景的候选基线，但要实际验证模型下载、CPU/GPU 推理、向量维度与查询效果。不要因为模型名称流行就假定它一定最适合你的数据。

### 5.2 混合检索的实现约束

`BM25Index` 应保存完整 chunk 数据，而非只保存文本。对每道查询：

1. 向量检索取一个候选集，例如 Top-10。
2. BM25 检索取一个候选集，例如 Top-10；应用同样的 `meeting_id` 过滤。
3. 两路结果都用 `chunk_id` 标识文档，并统一字段。
4. 用 RRF 只根据各自排名融合，不直接把 Chroma 距离与 BM25 原始分数相加。
5. 按 `chunk_id` 去重，并记录结果来自 `vector`、`bm25` 或两者。
6. 最终 Top-K 作为候选证据；最终 K 值由评测对比确定，而非固定认为 5 一定最好。

RRF 核心公式：

\[
\operatorname{RRF}(d)=\sum_{r\in R}\frac{1}{k+\operatorname{rank}_r(d)}
\]

通常从 `k=60` 开始即可，但这不是必须值；先使用默认值建立基线，再通过实验决定是否需要调整。RRF 的最终 `rrf_score` 是融合分数，不应被当成概率或与向量距离直接比较。

### 5.3 常见实现错误检查

- `meeting_id` 过滤在向量、BM25 两条路径都生效。
- BM25 索引与 SQLite 使用相同的有效版本和 chunk ID。
- RRF 去重按 `chunk_id`，同一路检索中不要重复累加同一条记录。
- `retrieval_method` 作为来源集合处理，避免结果出现重复的 `vector+vector`。
- 如果查询中没有词命中，BM25 可能返回空列表，混合检索仍应正常使用向量结果。
- `top_k`、候选集大小和过滤条件做参数校验。
- 全局检索与单会议检索必须分别测试。

---

## 6. 评测体系：先评测检索，再评测端到端

### 6.1 评测集怎么标注

首版人工标注 30–50 道问题即可启动，但应从多场会议抽取样本；如果当前只有一场会议，先验证功能，不能宣称已验证跨会议能力。

每题至少标注：

- `id`、`category`、`question`
- 可选的 `meeting_id` 过滤条件
- `relevant_chunk_ids`：该题全部已知相关证据 chunk ID
- 对答案问题：参考答案要点、应引用的 chunk ID、预期 speaker/source type
- 对无答案问题：`expected_behavior: "refuse"`
- 对时间定位题：预期时间范围或允许误差

建议覆盖：单事实、精确关键词/人名/数字、语义改写、说话人归属、跨片段综合、跨会议追踪、无答案、纪要与转录冲突、时间定位、指定会议过滤。

**标注时应先检查 chunk 是否切得合理。** 如果正确证据被错误切分、时间戳错误或被丢失，评测结果会混淆数据问题与检索问题。

### 6.2 正确计算检索指标

令某题标注相关集合为 `G`，实际 Top-K 返回集合为 `R_K`：

- **Hit@K**：若 `G ∩ R_K` 非空则为 1，否则为 0。
- **Recall@K**：`|G ∩ R_K| / |G|`。对于含多个必要证据的题目，这个指标能区分“只找到一个”与“找齐证据”。
- **MRR**：对每道有相关证据的问题，取第一个相关 chunk 排名 `rank` 的倒数；若没命中则为 0，最后对题目求平均。

```python
retrieved = set(retrieved_chunk_ids[:top_k])
relevant = set(relevant_chunk_ids)

if relevant:
    hit_at_k = int(bool(retrieved & relevant))
    recall_at_k = len(retrieved & relevant) / len(relevant)
else:
    # 无答案题目不参与正向 Recall@K 汇总，单独进入拒答评测
    hit_at_k = None
    recall_at_k = None
```

汇总时应对每道可回答题分别计算 Recall@K 后求平均；不要把所有 chunk 混在一起只算一个总比例。Hit@K 和 Recall@K 分别展示。MRR 的分母应包含未命中的可回答问题（其 reciprocal rank 为 0），不能只对命中题求平均。

### 6.3 端到端评测

检索评测不等于答案评测。第二层评测必须真正调用 LangGraph 工作流，并按人工标注或人工复核检查：

- **答案正确性**：事实是否正确、是否覆盖问题的必要要点。
- **证据忠实度**：每个关键结论能否被引用片段支持。
- **引用准确率**：引用是否来自实际检索结果；chunk ID、会议、说话人、时间是否匹配。
- **拒答表现**：无答案题是否拒绝编造；有答案题是否错误拒答。
- **工程指标**：端到端 P50/P95 延迟、LLM 调用数、估算成本、超时率和失败率。

不要只用 `expected_answer_contains` 检查答案。它可作为自动化的初步检查，但对语义等价、部分回答、事实冲突和引用忠实度，应该使用人工判定或明确的结构化规则。

### 6.4 无答案问题如何评估

不能用 `len(search_results) == 0` 判断无答案，也不能把 Chroma 距离大于某个固定数字直接当作通用拒答规则。向量库通常会返回 Top-K，即使所有结果都不相关；距离的意义还会随模型和距离度量变化。

无答案拒答必须在工作流层测试：最终是否拒绝回答或明确说明资料不足；如果系统给出部分回答，必须能指出已证实的部分，并明确缺少的证据。可以将检索分数作为特征，但阈值必须基于本项目验证集校准。

### 6.5 防止把测试集调“过拟合”

- 开发过程中用 dev 集分析错误和调参数。
- 保留一小部分冻结的 holdout 问题，只在阶段性评估时查看。
- 30–50 条可作为 MVP 起点，但样本少时指标波动很大；报告题数、会议数和类别分布，不夸大结论。
- 比较向量检索和混合检索时，使用同一数据、同一问题、同一 K 与相同过滤条件。
- 每次关键改动保存配置和结果，避免只保留最好的那次结果。

建议结果文件包含：运行时间、Git commit、embedding 模型、分块参数、top-k、融合参数、每类指标和失败案例。不要只在 README 中手工写一个百分比。

---

## 7. LangGraph 工作流：受控、可观测、有上限

### 7.1 推荐流程

`analyze_question → retrieve → check_evidence → (generate | rewrite → retrieve | refuse) → validate_citations → return`

问题分析第一版不必强行让 LLM 做复杂规划，可以先解析用户是否指定会议，以及问题是单事实、说话人定位还是跨片段问题。只有当评测发现原始查询经常无法召回时，再引入查询改写。

### 7.2 State 建议字段

- 输入：`question`、`meeting_id`、`session_id`
- 查询：`search_query`、`seen_queries`
- 检索：`retrieved_docs`、检索方法与耗时
- 证据判断：`evidence_sufficient`、`evidence_score`、`evidence_missing`
- 控制：`retry_count`、`max_retries`、`error`
- 输出：`answer`、`source_chunk_ids`、`citation_errors`、`should_refuse`

LangGraph 节点建议返回需要更新的 state 字段，而不是依赖原地修改共享 state；每个节点输入输出字段保持稳定，便于单元测试。

### 7.3 路由规则

必须同时满足“证据充分”和“校准后的证据阈值”才进入生成。空检索直接视为证据不足。示例规则：

```python
def route_after_check(state) -> str:
    if state.get("error"):
        return "refuse"

    sufficient = state.get("evidence_sufficient", False)
    score = state.get("evidence_score", 0.0)
    threshold = state["evidence_threshold"]  # 从配置传入，由验证集校准

    if state.get("retrieved_docs") and sufficient and score >= threshold:
        return "generate"

    can_retry = state.get("retry_count", 0) < state.get("max_retries", 2)
    query = state.get("search_query", "").strip()
    seen_queries = set(state.get("seen_queries", []))
    if can_retry and query and query not in seen_queries:
        return "rewrite"
    return "refuse"
```

此代码只展示路由意图，完整实现还要确保 `seen_queries` 在每轮更新、改写后的 query 非空且与之前不同，并正确连好 LangGraph 节点和结束边。

### 7.4 证据充分性检查的边界

- LLM 返回的 `score` 是启发式判断，不是天然校准的概率。
- 使用 JSON/结构化输出，并校验字段类型、分数范围和必需字段。
- 解析失败时，不应默默假设证据充分；转入一次受限重试或拒答。
- “相关”不等于“充分”：例如问“每位嘉宾分别持什么态度”，检索结果必须覆盖各嘉宾，而不是只找到一个人的发言。
- 可通过问题类型设置证据覆盖要求：单事实需要一条直接证据；多方观点或决策变化通常需要多条证据。
- 每次重试有明确的次数和调用预算。初始最多重试 1–2 次；如果改写结果与原 query 相同，就不再重试。

### 7.5 引用校验：不要让模型发明时间戳

推荐做法：

1. 将检索结果在 Prompt 中编号为 `[S1]`、`[S2]`……，让模型只引用这些编号。
2. 模型生成答案后，解析引用编号并检查它们是否属于本次检索结果。
3. 由应用层根据 `chunk_id` 获取真实的会议名、说话人、时间范围和来源类型，再渲染引用信息。
4. 如果引用编号不存在、时间字段缺失却声称有时间、或引用了不支持该观点的片段，则标记为校验失败；按策略重试一次或返回带说明的答案。
5. UI/API 同时返回 `answer` 和结构化 `sources`，不要只返回嵌在自然语言中的字符串引用。

这比要求 LLM 自由生成 `[会议名, 发言人, 125s–148s]` 更稳健，因为来源元数据由代码而不是模型生成。

### 7.6 Checkpointer 与日志

当前只做单轮问答，可以暂不配置 Checkpointer。只有需要跨请求恢复同一对话状态时，再基于当前 LangGraph 版本配置相应 Checkpointer 和 `thread_id`。

节点日志至少记录：节点名、耗时、检索文档数、重试计数、模型调用数、错误类型和最终路由。不要将完整敏感会议转录或 API Key 写入普通日志；调试内容需要脱敏。

---

## 8. LLM 客户端与 API 工程化

### 8.1 统一 LLM 客户端

新链路使用统一的异步客户端封装，至少包括：

- timeout 和有限次数重试。
- 只对超时、429 和适当的 5xx 错误执行退避重试；一般 4xx 参数错误不应无条件重试。
- 对 JSON 解析、空响应、API 错误做明确处理。
- 记录调用次数、耗时、模型名和错误类型，但不得记录 API Key。
- 管理 `httpx.AsyncClient` 生命周期，在 FastAPI lifespan/shutdown 中关闭连接。
- 调用次数、总耗时和平均耗时等统计应有明确并发保护或由外层 metrics 组件统计，避免多请求下的竞态。

先由新 RAG/Agent 模块使用这个客户端，旧音频管线暂时不动。确认新旧功能稳定后，再考虑统一旧接口。

### 8.2 FastAPI 与服务边界

先独立测试 RAG 服务和 LangGraph，再通过现有 FastAPI 添加问答路由。至少处理：

- 请求参数校验与会议 ID 不存在。
- 向量索引未就绪或 BM25 未初始化。
- LLM 超时、限流和返回格式错误。
- 同一会议重复上传、重建索引、删除会议。
- 异步任务的状态与失败信息。
- 并发调用时共享对象的生命周期。

SQLite 的元数据与 Chroma/BM25 的一致性应由入库服务统一管理；不要在 API 路由里散落同步逻辑。

---

## 9. 四阶段执行计划与验收标准

## 阶段一：最小 RAG 链路

**目标：** 新模块可独立运行，不破坏现有音频处理功能。

任务：

- [x] 先在本地确认 `SpeakerSegment` 的真实字段、排序和数据格式。
- [x] 实现结构化 chunk，保留真实时间边界、说话人、source type 和版本。
- [x] 定义 SQLite chunk 表及会议入库状态。
- [x] 实现向量入库、按 `meeting_id` 过滤的检索和统一返回结构。
- [x] 用已有 `output/` 会议数据完成入库与查询。
- [x] 最终来源由应用层根据 `chunk_id` 生成，不由 LLM 编造时间。
- [x] 给 chunk builder、入库、检索增加基础单元测试。

**验收：**

- [x] 每条 transcript chunk 的时间范围与其所含原始 segment 一致。
- [x] 同一数据版本重复执行入库，不会产生无法解释的重复或遗留 chunk。
- [x] 指定会议检索不会返回其他会议的结果。
- [x] 至少能演示一次“提问 → 检索 → 基于证据回答 → 查看出处”的完整链路。

阶段一实现与验收记录见 [docs/stage_one.md](docs/stage_one.md)。9 项基础测试通过；BGE CPU ONNX + Chroma 在现有两份纪要上完成入库和检索，并实际调用 DeepSeek。现有示例时间轴无发言文本，不能作为真实带时间 transcript 演示；时间边界用结构化 segment 测试验证。真实调用发现过合法引用编号对应错误证据的问题，已保留失败案例，不能宣称已完成阶段三引用忠实度验证。

补充验收：已从现有真实音频开头 60 秒运行旧 ASR/声纹入口，获得 7 条真实文本 segment、3 个 transcript chunk，完成 SQLite → Chroma → DeepSeek → 结构化出处及原始片段追溯，并记录一次真实回答的逐主张人工审查。首次错配已冻结为回归失败案例，未宣称修复。旧入口在进程级兼容依赖准备后完成有限冒烟；原环境直接导入仍存在历史依赖问题。详见 [docs/stage_one_followup.md](docs/stage_one_followup.md)。

达到以上条件后，可以开始投递，不用等四周全部完成。

## 阶段二：评测先行，优化检索

**目标：** 通过相同评测集比较向量检索与混合检索。

任务：

- [ ] 从至少数场会议准备第一批人工标注题；如果当前数据不足，明确记录限制。
- [ ] 为可回答问题标注全部已知相关 chunk ID。
- [ ] 正确实现 Hit@K、Recall@K、MRR，并按类别统计。
- [ ] 先跑纯向量检索基线，保存参数和结果。
- [ ] 实现 BM25 与 RRF；确保会议过滤、元数据和版本一致。
- [ ] 比较向量与混合检索，测试多个候选 K。
- [ ] 记录 3–5 个失败案例，并分类为切分、检索、元数据、过滤或标注问题。
- [ ] 根据真实结果决定是否需要 Reranker；没有证据表明必要时不加。

**验收：**

- [ ] 评测结果可以由脚本重复运行。
- [ ] Recall@K 和 Hit@K 是不同字段，定义正确。
- [ ] 全局检索、单会议过滤和无答案问题均有测试。
- [ ] 对比实验使用同一批问题和相同条件。

## 阶段三：LangGraph 有界工作流

**目标：** 处理证据不足、失败兜底和引用校验。

任务：

- [ ] 实现问题分析、检索、证据检查、生成、改写和拒答节点。
- [ ] 路由同时考虑 `evidence_sufficient`、阈值、空检索与重试预算。
- [ ] 检测重复/空查询，防止无效循环。
- [ ] 生成结果只引用检索证据编号；应用层核验真实来源元数据。
- [ ] 对 JSON 解析异常、LLM 超时、检索异常制定可测的处理路径。
- [ ] 加节点级耗时、调用数、重试次数与错误日志。
- [ ] 用评测集运行端到端测试，人工检查答案和引用。

**验收：**

- [ ] 充分证据可正常回答。
- [ ] 无关证据不会被直接当成充分证据。
- [ ] 重试次数有上限，重复改写不会无限循环。
- [ ] 无答案题能够被正确拒答或明确标注证据缺失。
- [ ] 引用中的 chunk、说话人和时间均来源于本次检索记录。

## 阶段四：工程打磨和面试准备

**任务：**

- [ ] 将新链路接入 FastAPI。
- [ ] 完善会议列表、详情、重新入库和删除操作。
- [ ] 完成异常处理、接口测试、配置和日志脱敏。
- [ ] 固定 Python 与依赖版本，构建锁文件，并在干净环境重新安装测试。
- [ ] 补齐 README、架构图、运行方式、示例数据说明和限制。
- [ ] 清理旧文件前确认是否仍被 import 或用于关键流程；无用旧文件先归档，不盲目移动。
- [ ] 准备 5 分钟项目介绍、真实实验结果、失败案例与设计取舍。

**最终验收：** 新环境可以依 README 运行；测试能复现核心链路；简历中每条技术描述都能通过代码或测试证明。

---

## 10. 依赖管理建议

不要照搬上一版中诸如 `langgraph~=0.2`、`langchain-huggingface~=0.1` 等过时的版本猜测，也不要把所有依赖写成开放的 `>=` 范围后就认为环境可复现。

建议做法：

1. 先固定 Python 版本，并在干净虚拟环境中安装直接依赖。
2. 参考官方集成文档，使用单独的 Hugging Face 与 Chroma 集成包：
   - `langchain-huggingface`
   - `langchain-chroma`
   - `langgraph`
   - `langchain-core` / `langchain-text-splitters`（只在实际使用时添加）
   - `rank-bm25`、`jieba`、`httpx`、`pydantic`、`fastapi` 等。
3. 先验证导入、创建索引、写入、查询、删除、LangGraph 编译与调用，再锁定具体解析出的版本。
4. 用 `uv lock` / `uv sync` 或 `pip-tools` 生成可复现锁文件；如果继续用 `pip freeze`，确保它来自干净的项目虚拟环境，而不是混装了其他项目的全局环境。
5. 至少在本地开发环境从头安装一次锁文件并运行测试。

官方参考：

- [LangChain embedding integrations](https://docs.langchain.com/oss/python/integrations/embeddings)
- [Hugging Face embedding integration 示例](https://docs.langchain.com/oss/python/integrations/providers/snowflake)（示例展示 `langchain_huggingface.HuggingFaceEmbeddings` 的使用方式）
- [LangGraph StateGraph reference](https://reference.langchain.com/python/langgraph/graph/state/StateGraph)
- [Chroma Python reference](https://docs.trychroma.com/reference/python)
- [Chroma 数据更新与 upsert](https://docs.trychroma.com/docs/collections/update-data)

不要为了追逐最新版本而升级运行稳定的旧管线。版本选择的验收标准是：API 兼容、可复现、测试通过。

---

## 11. 面试表达：只讲已完成且能证明的内容

### 11.1 项目介绍的推荐顺序

1. **问题：** 旧版问答把长转录直接塞进 Prompt，容易截断，无法稳健支持跨会议检索。
2. **架构：** 保留音频转录与说话人识别，在其后增加带来源元数据的 chunk、向量检索与 BM25 混合检索。
3. **可追溯性：** chunk 保留会议、说话人和时间；答案引用由应用层从检索结果中生成和验证。
4. **工作流：** 使用 LangGraph 编排检索、证据检查、有限重试、生成与拒答，而不是为了复杂而使用多 Agent。
5. **评测：** 展示基线、优化方案、真实指标、失败案例及仍未解决的问题。

### 11.2 必须避免的说法

- 没有实测就说“Recall@5 从 72% 提升到 85%”。
- 没有端到端测试就声称“引用准确率达到某比例”。
- 只有单场会议时声称“已经验证跨会议问答”。
- 只有规则分支时声称“Agent 能自主规划复杂任务”。
- 仅靠 Prompt 要求引用就声称“彻底解决幻觉”。

可以诚实地说：这是个人项目的工程验证版，当前重点是验证检索质量、证据链和故障处理，而不是替代成熟商业会议产品。

### 11.3 回答“为什么不直接用腾讯会议？”

> 如果只是生成单场会议纪要，我会优先使用成熟产品。这个项目不是要重新造一套商业会议平台，而是用会议场景验证 AI 应用工程中的数据切分、混合检索、引用追溯和有界工作流。我重点评估的是：系统能否从多场会议中找到正确证据，给出能核验的来源，并在证据不足时避免编造。项目是否有效，我会用同一套人工标注问题比较检索基线与优化方案，而不是只展示一个能聊天的界面。

只有在这些能力实际完成并评测之后，才能把上面的话作为项目成果陈述。

---

## 12. 结果记录模板

每次对比实验建议保存为 JSON/CSV，至少包括：

- 运行时间、Git commit、Python 和依赖锁文件版本。
- 语料版本、会议数量、chunk 数量和来源类型分布。
- embedding 模型、chunk 长度、停顿边界参数。
- 检索模式（vector / BM25 / hybrid）、候选 K、最终 K、RRF 参数。
- Hit@K、Recall@K、MRR、分类指标。
- 端到端答案正确率、引用准确率、正确拒答率、错误拒答率。
- P50/P95 延迟、平均调用次数、失败率与成本估算。
- 3–5 个典型失败案例：问题、正确证据、实际 Top-K、错误环节、准备尝试的改进。

最终 README 只展示真实结果，并说明评测数据规模、测试环境和评估方式。

---

## 13. 最终执行清单（按优先级）

### P0：先完成

- [ ] 从原始 `SpeakerSegment` 构造时间准确的 chunk。
- [ ] SQLite 保存 chunk 原文和元数据，Chroma 做向量检索。
- [ ] 完成最小的检索、答案和结构化来源链路。
- [ ] 标注第一批相关 chunk，计算正确的 Hit@K / Recall@K / MRR。

### P1：随后完成

- [ ] BM25 + RRF，数据版本与过滤一致。
- [ ] 有界 LangGraph 工作流，处理证据不足、重试和拒答。
- [ ] 应用层引用校验、节点级日志、端到端评测。

### P2：看实际需要再做

- [ ] Reranker。
- [ ] Checkpointer / 跨会话记忆。
- [ ] 更复杂的多跳检索、多 Agent 或大规模部署。

**最终判断：** 不需要再推翻架构。优先修正指标定义、时间戳边界和评测闭环，然后按阶段交付。每个阶段通过验收后就可以开始投递；不要等所有“规划功能”完成才行动。
