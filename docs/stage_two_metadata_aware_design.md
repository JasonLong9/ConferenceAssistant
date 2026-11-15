# 阶段二元数据检索受控实验设计

## 目的与边界

本文件只定义实验，不实现或接入任何新的检索器，也不修改现有向量、BM25、RRF 基线。实验应使用同一份冻结语料、同一份人工标注问题、同一组会议过滤条件和同一套指标。现有基线结果、冻结语料、人工标签和阶段一记录必须保持不变。

当前实验仅用于回答“元数据字段是否改善检索排序”这一受控问题。即使某个方案在当前开发集上变好，也不能据此宣称泛化能力或引入 Reranker。

## 当前实现审查

### 字段流向

| 字段 | 向量检索 | BM25 | RRF | 备注 |
| --- | --- | --- | --- | --- |
| `content` | 嵌入和查询 | 分词、词频和 BM25 评分 | 只使用两路排名 | 唯一参与当前相关性计算的字段 |
| `chunk_id` | 作为结果 ID | 作为文档 ID 和并列排序键 | 去重和并列排序键 | 来自冻结 `chunks.jsonl`，不得重建 |
| `meeting_id` | 检索前硬过滤 | 检索前硬过滤 | 过滤后融合，并再次支持过滤 | 不作为当前文本相关性分数 |
| `speaker_id` | 仅随结果返回 | 仅随结果返回 | 从冻结语料恢复后随结果返回 | 不嵌入、不分词 |
| `source_type` | 仅随结果返回 | 仅随结果返回 | 随结果返回 | 不参与当前评分 |
| `meeting_name` | 仅随结果返回 | 仅随结果返回 | 随结果返回 | 不参与当前评分 |
| `start_time`, `end_time` | 仅随结果返回 | 仅随结果返回 | 随结果返回 | 不参与当前评分 |

具体证据如下：

- `meeting_rag/vectors.py` 和 `evaluation/vector_index.py` 将 `chunk["content"]` 传给现有 Embedding adapter；元数据在结果对象中保留，但没有进入嵌入输入。
- `meeting_rag/bm25.py` 只从 `content` 构建分词、词频、文档长度和 BM25 分数。当前 tokenizer 为无外部依赖的 `unicode-cjk-char-bigram-v1`，保留中文片段、数字和 `Speaker_0` 这类英文标识；它不会看到 `speaker_id` 字段本身。
- `meeting_rag/hybrid.py` 仅依据两路的名次计算 `rrf_k=60` 的 Reciprocal Rank Fusion；它不重新计算内容或元数据相关性。
- 会议过滤在向量/BM25 查询前执行，RRF 也接收会议范围。结果元数据来自冻结 chunk，而不是由检索器重新推断。

这解释了 Q07 和 Q09：`Speaker_1`、`Unknown` 只在元数据中，正文分别为“中央电视台的新闻联播”和“好”，所以当前两路无法直接按说话人标签匹配。现有结果中 Q07 的 C7 在向量排名第 3、BM25 因全为 0 分按 `chunk_id` 排序；Q09 的 C9 在向量排名第 2、BM25 排名第 3。该现象是元数据未参与匹配的证据，不等于已经证明某一种新评分方案一定有效。

## 对照组

### A：当前 content-only BM25

A 直接复用现有 BM25 实现、分词器、参数、过滤和排序规则，作为不可变对照。使用现有 BM25 索引指纹和结果目录，不重建、不覆盖。A 的目的不是重新获得更高分，而是为每次消融提供同语料、同问题、同 K 的基线。

### B：metadata-aware BM25

B 使用独立模块、独立配置和独立索引指纹。原始 `content` 不修改，也不把元数据拼接回正文；文档保存为结构化字段：

```text
content_tokens
speaker_id_tokens
source_type_tokens
meeting_name_tokens
```

建议的第一版评分为“正文 BM25 主分数 + 元数据字段的有限加分”，并明确写入配置，而不是隐式改变 BM25：

```text
score = content_bm25
      + w_speaker * speaker_exact_match
      + w_source_type * source_type_exact_match
      + w_meeting_name * meeting_name_exact_match
```

其中 `speaker_exact_match`、`source_type_exact_match`、`meeting_name_exact_match` 只在查询 token 与对应字段的规范化 token 完全相等时为 1，否则为 0。建议初始权重从 `w_speaker=1.0`、`w_source_type=0.5`、`w_meeting_name=0.5` 开始，并在配置中固定；这些权重是待审查的实验假设，不是已验证结果。更稳妥的实现可以先输出各字段命中信号和正文分数，再在独立实验中比较权重，避免把字段加分误认为 BM25 内容分数。

字段规则应推广到所有同类元数据，而不是为 Q07/Q09 写特例：

- `speaker_id`：保留大小写、下划线和数字；查询中的 `Speaker_1`、`Unknown` 可精确命中。
- `source_type`：使用枚举值精确匹配，例如 `minutes`、`transcript`。
- `meeting_name`：采用与该字段一致的 Unicode 规范化和确定性 token 化；精确命中优先，不能凭相似字符串改变会议过滤。
- `meeting_id` 仍然是硬过滤条件，不计入评分，避免相关性分数绕过会议范围。

排序规则固定为总分降序，分数相同按 `chunk_id` 升序；实际返回数小于 K 时保留真实数量。结果必须同时返回正文分数、各字段命中信号、原始元数据和最终 rank，便于审计。

### C：metadata-aware vector（候选设计）

C 只作为后续独立实验，不修改现有向量基线。候选方案是为每个字段建立独立向量通道，或将规范化元数据作为明确的附加输入通道，再用固定权重合并相似度：

```text
score = a * cosine(content_query, content_doc)
      + b * speaker_match
      + c * source_type_match
      + d * meeting_name_match
```

这里的元数据项应是可审计的精确或字段级相似度信号，而不是把字段偷偷拼进正文后重新下载或替换模型。C 必须使用本地已核实模型、固定 revision、独立 index fingerprint，并记录每个通道的分数。若无法在当前环境可靠复用模型或验证输入格式，应阻塞 C，而不是静默更换模型。C 的结果不能覆盖向量 `vector_01`/`vector_02`。

## 必须覆盖的问题与场景

- Q07：查询 `Speaker_1`，预期 C7 的 `speaker_id` 精确匹配；报告元数据加分前后在 K=1、2、3 的变化。
- Q09：查询 `Unknown`，预期 C9 的 `speaker_id` 精确匹配；不能把返回 C9 解释为对说话者现实身份的确认。
- Q01-Q06、Q08：保留正文语义问题，检查元数据通道是否造成原有相关 chunk 排名退化。
- Q06：全局检索必须考虑 C1 与 C4，会议过滤为空时允许三个会议；不能先全局打分再跨过滤范围返回。
- Q02、Q04、Q06：分别验证多个相关 chunk 的 Recall@K，不把 Top-1 只有一个相关证据误报为零命中。
- Q10：单独记录实际返回结果，不进入正向 Hit/Recall/MRR 平均，也不能仅凭检索未命中自动推断无答案。
- 指定会议题：过滤后所有返回结果的 `meeting_id` 必须等于题目范围；全局题允许全部冻结会议。

## 公平消融与结果产物

每个方案都使用完全相同的：

- `eval_data/stage_two_v1/chunks.jsonl` 和 corpus fingerprint；
- `annotations/stage_two_v1/questions.ai_proposed.jsonl` 及其 SHA256；
- 题目中的 `meeting_id` 过滤条件、K 集合（1、2、3，全局题可加 5）；
- 相关 chunk 定义、Hit@K、Recall@K、MRR@K 计算和 Q10 单独处理规则。

建议新增独立目录和配置（实施时再创建）：

- `meeting_rag/metadata_bm25.py`：B 的字段解析、字段分数和结果结构；
- `meeting_rag/metadata_vector.py`：若 C 获准实施的独立向量通道；
- `evaluation/configs/stage_two_v1_metadata_bm25.json`；
- `evaluation/configs/stage_two_v1_metadata_vector.json`；
- `evaluation/metadata_run.py`：读取冻结语料、运行指定方案并保存逐题结果；
- `evaluation/metadata_compare.py`：按相同 `question_id` 配对 A/B/C，输出绝对指标和差值；
- `tests/evaluation/test_metadata_retrieval.py`：字段、过滤、稳定性和退化测试。

每次运行应记录 corpus/index/question fingerprint、字段规范化规则、权重、候选深度、K、过滤范围、排序规则、逐题排名和每个字段的命中信号。运行目录必须与现有 `vector_*`、`bm25_*`、`hybrid_*` 分离。

比较报告必须同时列出提升和退化：按题目比较排名变化、各 K 的 Hit/Recall/MRR、Q10 结果和错误。不能只挑 Q07/Q09，也不能用优化后的题目或标签替换原问题集。A 应重新读取现有基线结果作一致性校验，若不一致则停止比较并解释原因。

## 测试设计

在实现 B（以及获准后的 C）前，先加入以下测试，测试数据使用小型内存 chunk，不触碰冻结目录：

1. `Speaker_1`、`Unknown`、数字和下划线的字段精确匹配；字段命中信号可审计。
2. `source_type`、`meeting_name` 的匹配可推广，且不会把字段值写入或修改 `content`。
3. 正文语义问题在无字段命中时仍按 A 的内容排序；元数据通道不能无条件把非相关 chunk 推到前面。
4. 指定会议过滤不会跨会议；全局题可返回不同会议。
5. 多相关 chunk 的 Recall@K、单相关 chunk 的 Hit/MRR，以及 K 超出可用 chunk 数时的真实返回数。
6. Q10 只写入独立结果区，不进入正向指标平均。
7. 分数并列按 `chunk_id` 升序；连续运行逐题 ID、字段信号、分数和指标完全一致。
8. 结果保留完整正文和所有冻结元数据，且 chunk ID 集合与输入一致。
9. A 的原始排名和指标在实验前后不变；B/C 的差异只能来自已记录的字段通道和配置。

## 实施顺序与验收条件

1. 先冻结 B 的字段规范化、权重、输出 schema 和配置；运行 schema、语料 fingerprint、问题 `--require-reviewed` 及输入 ID/会议范围校验。
2. 实现 B 的独立索引和单元测试；用 Q07/Q09、正文题、多相关题、指定会议题和 Q10 做一次小规模 dry run。
3. 连续运行 B 两次，比较逐题 ID、分数、排名和指标；确认 A 的既有结果未改变，执行阶段一/RAG 回归和 `git diff --check`。
4. 只在 B 的结果和解释通过审查后，决定是否实施候选 C。C 需重复相同的 fingerprint、过滤、稳定性和非回归验收。
5. 输出 A/B（以及获准时 C）的配对比较，明确记录每个退化案例、未证实根因和 Q10 的单独结果。

建议的验收命令（实施阶段使用，当前设计阶段不执行新的实验）：

```powershell
.\.venv-rag\Scripts\python.exe -B -m evaluation.schema `
  --questions annotations/stage_two_v1/questions.ai_proposed.jsonl `
  --require-reviewed
.\.venv-rag\Scripts\python.exe -B -m pytest tests/evaluation/test_metadata_retrieval.py -q
.\.venv-rag\Scripts\python.exe -B -m evaluation.metadata_run `
  --config evaluation/configs/stage_two_v1_metadata_bm25.json `
  --run-dir eval_runs/stage_two_v1/metadata_bm25_01
.\.venv-rag\Scripts\python.exe -B -m evaluation.metadata_compare `
  --baseline eval_runs/stage_two_v1/bm25_01 `
  --candidate eval_runs/stage_two_v1/metadata_bm25_01
git diff --check
```

命令中的文件和模块是实施建议，不代表本轮已经创建或运行。当前设计轮次只应新增本文件。

## 数据限制与当前建议

冻结语料只有 9 个 chunk、10 道 dev 题，其中仅有一个约 60 秒的真实转录，且包含未经声纹核验的 `Unknown`/`Speaker_*` 标签；两份纪要主题相近，独立会议来源也有限。样本不足以判断元数据方案或 Reranker 的稳定收益，更不能代表生产会议分布。

当前建议先实施 B 作为可解释的受控消融，保留 A 作为不可变对照；只有在更多人工核验题和更大、来源独立的语料上重复观察到稳定收益，才考虑 C 或 Reranker。任何 Q07/Q09 的改善都必须与 Q01-Q06、Q08、Q10 的结果和退化一起报告。
