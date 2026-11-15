# 阶段二后续：真实语料与人工评测集扩充方案

## 本轮边界

本文件是只读盘点后的实施方案。本轮不修改检索算法、现有基线、冻结语料、人工标签或阶段一记录，也不运行新的检索实验。

当前正式评测语料仍是 `eval_data/stage_two_v1/`：3 个会议、9 个 chunk、10 道 dev 题。后续扩充必须建立新的语料版本，例如 `stage_two_v2`，不得覆盖 `stage_two_v1` 或既有 `vector_*`、`bm25_*`、`hybrid_*`、`metadata_bm25_*` 结果。

## 只读盘点结果

### 已正式冻结、来源链完整

`eval_data/stage_two_v1/` 是目前唯一已完成正式冻结的语料：包含 manifest、corpus fingerprint、9 个真实 chunk、会议版本和人工审核问题。它继续作为 A/B/C 及 metadata-aware BM25 的不可变对照。

现有 3 个会议及其 chunk 来源为：

- `meeting-134939`：第一份硒元素与健康主题纪要，3 个 minutes chunk。
- `meeting-154238`：第二份硒/补锌主题纪要，3 个 minutes chunk。
- `real-arbitration-excerpt`：约 60 秒真实音频片段，3 个 transcript chunk，包含 `Speaker_0`、`Speaker_1` 和 `Unknown`。

### 可候选纳入，但尚未完成来源核验

项目中发现以下材料，不能仅因文件存在就视为正式评测来源：

- 根目录和 `test_file/` 下的 `8.20.mp3`、`8.28.mp3`、`admin.mp3`、`audio.mp3`、`河北人设仲裁需求会-1.mp3`、`2025年08月09日 15点28分.m4a`，以及若干 `temp_*.mp3`。
- `output/rag_real/meeting_excerpt.wav` 和 `output/rag_real/raw_transcript.json`。它们是当前真实转录链的有价值候选，但必须核对原始音频哈希、转录生成时间、模型/配置、segment 数量和是否与已有 3 个 transcript chunk 一一对应。
- `output/` 下的会议纪要、会议内容和带发言人转写文件，例如 `会议纪要_20250711_134939.md`、`会议纪要_20250711_154238.md`、`会议内容_20250711_134915.md`、`会议内容_20250711_154205.md`。这些文件与当前正式会议 ID 可能有关，但纳入前要核对生成来源、原始输入和版本。
- `test_output/` 下的 8 月 20 日、8 月 28 日处理结果，以及 `temp_output/` 下大量会议纪要/会议内容文件。它们看起来包含多个主题和重复/近似标题，可能是历史运行产物或派生摘要；在没有 source manifest 和原始音频映射前，标为候选或演示，不得混入正式语料。

### 明确属于演示/测试，不纳入正式语料

- `pyannote-audio-main/tests/data/*.wav`、`pyannote-audio-main/pyannote/audio/sample/sample.wav` 和 tutorials 资源是第三方库测试/示例音频。
- `whisper-large-v3/` 是本地模型文件，不是会议数据。
- `api_test_report*.json`、`*_qa_result*.json`、调试报告和示例文档是运行记录，不是可直接检索的原始会议材料。
- `.rag-demo`、hash embedding 演示库以及任何没有原始来源映射的派生文本都不纳入正式评测。

## 语料扩充目标与 ID 原则

第一批目标是至少 5–8 个来源独立的会议、每会 10–30 个 chunk，总量约 80–200 个 chunk；其中至少：

- 3 个以上真实带时间 transcript 会议；
- 2 个以上 minutes 会议；
- 至少 2 个主题相近但来源独立的会议，用于检查近似内容混淆；
- 至少 1 个内容主题与现有硒/补锌纪要不同的会议，避免指标被单一主题支配。

所有新 chunk 必须由正式 Builder 从原始 segment 或已审查纪要生成。保留原始 `chunk_id`；同一会议/版本重跑必须得到相同 ID。ID 生成输入、chunking 版本、source_version、ready_version、speaker_id、时间范围和原始 segment 引用全部写入新的 manifest/chunks 快照。

不得把新内容追加进 `stage_two_v1`。新版本使用独立目录，例如：

```text
eval_data/stage_two_v2/
  manifest.json
  chunks.jsonl
  README.md
```

旧会议若仍纳入 v2，应从已冻结数据复制其真实 chunk 记录和 ID，而不是重新切分或重新生成 ID；新会议使用新的稳定 ID 命名空间，避免与旧 ID 冲突。

## 数据准备与来源追溯流程

1. 建立候选来源清单：`source_id`、原始文件路径、文件 SHA256、文件类型、会议名称、录音时长、取得方式、许可/可用性说明。
2. 对音频运行已有音频管线或读取已有结构化转录，保存原始 segment JSON；记录模型、revision、tokenizer、运行命令和时间。
3. 对纪要确认是原始会议纪要还是自动摘要。自动摘要必须记录生成输入和工具版本；未经人工核对的摘要不能作为 ground truth。
4. 用现有 Builder 生成 chunk，做时间边界、segment 覆盖、完整文本和元数据一致性检查。
5. 通过公开数据接口或现有正式导入流程核对 SQLite/Chroma 与导出记录；不访问内部 Chroma SQLite 替代公开 API。
6. 生成新的 manifest、chunks JSONL 和 corpus fingerprint。manifest 必须记录来源目录、会议 ID、source_version、embedding 及 chunking 信息、缺失项和相似会议限制。
7. 对每个候选会议进行人工来源审查；只有审查通过的会议进入 `stage_two_v2`。

## 下一批人工问题设计

每个会议至少准备 12–20 道候选题，最终人工审核集建议 60–100 题。题目必须从冻结 chunk 原文出发，不使用外部常识补全答案。

建议覆盖矩阵：

| 类型 | 设计要求 |
| --- | --- |
| 普通语义 | 主题、结论、行动项、人物发言内容；答案可能跨相邻 chunk |
| 精确词语 | 专名、数字、元素名称、产品名、政策词，要求忠实保留原文写法 |
| speaker 元数据 | `Speaker_0`、`Speaker_1`、`Unknown` 或人工确认的 speaker label；不得推断现实身份 |
| source_type 元数据 | transcript/minutes/真实转录/会议纪要等明确来源词，测试字段匹配但不改正文 |
| meeting 过滤 | 指定会议题和全局题各占一部分；指定会议证据不得越界 |
| 多证据 | 2–4 个相关 chunk，明确每个 chunk 的必要性，测试 Recall@K |
| 无答案 | 通读指定范围后确认缺口；不能把一次检索未命中当作无答案 |
| 近似会议 | 全局题要求分别报告相似会议的对应说法，防止跨会议混淆 |

每题保存：问题 ID、corpus fingerprint、split、category、meeting_id、expected_behavior、完整 `relevant_chunk_ids`、不确定性、证据缺失说明、相似内容说明和限制确认。AI 可提供候选题，但 `reviewed`、reviewer 和 reviewed_chunk_ids 只能由人工审核填写。

## 开发集与独立测试集

当前 10 道题全部是 dev，不能继续作为独立测试集。v2 建议：

- **dev**：按会议划分，约 60% 会议；允许用于固定字段规则、权重和实现调试。
- **holdout/test**：至少 2 个完整、来源独立的会议，约 20–30% 会议；问题在实现和权重冻结后才标注/揭示。
- **stress/diagnostic**：可从 dev 会议制作，但只用于分析元数据、过滤、多证据和无答案，不汇入泛化指标。

必须按会议分组切分，不能把同一会议的相邻 chunk 分到 dev 和 test。主题高度相似的纪要应归入同一 split，或明确标记为 near-duplicate group，避免摘要模板和事实泄漏。若只有一个音频会议，不能声称有独立 transcript 测试集。

## 新评测版本与公平比较

建立新的问题与运行目录：

```text
eval_data/stage_two_v2/
annotations/stage_two_v2/questions.jsonl
evaluation/configs/stage_two_v2_*.json
eval_runs/stage_two_v2/{vector,bm25,hybrid,metadata_bm25}_*
```

v2 运行必须记录新的 corpus fingerprint、问题文件 SHA256、index/config/experiment fingerprint、代码指纹、会议过滤、K、排序规则和运行限制。v1 的结果只读引用，不复制或覆盖。

所有对照（content-only BM25、metadata-aware BM25、纯向量、RRF）使用同一 v2 语料、同一问题文件、同一 split 和同一过滤条件。K=1、2、3 固定；全局题可额外 K=5。Q10 类无答案题独立报告，不进入正向 Hit/Recall/MRR 平均。

## 何时评估 metadata-aware vector

在 v2 语料和人工集完成前，不实现 metadata-aware vector。只有满足以下条件才进入下一决策：

1. v2 至少包含多个来源独立会议和足够的 speaker/source_type 题，且 test split 未参与权重选择。
2. metadata-aware BM25 在 dev 上改善元数据题，同时没有在普通语义、多证据、指定会议和无答案题上产生系统性退化。
3. B 组收益在 holdout/test 上仍存在，且不是由单个 `Speaker_1`/`Unknown` 题驱动。
4. 需要明确 C 组的向量输入/字段通道、固定模型版本和独立 index fingerprint。

届时至少比较：content-only vector、metadata-aware vector、content-only BM25、metadata-aware BM25，并可将各自结果与 RRF 配对。必须报告逐题差异、字段命中证据、总体及分类指标、退化案例和置信限制。若 BM25 已稳定解决结构化元数据问题，而向量没有新增独立收益，则不应为了“统一”而引入 metadata-aware vector。

## 推荐文件与验收指标

推荐新增：

- `docs/stage_two_corpus_inventory.md`：来源盘点和核验状态；
- `eval_data/stage_two_v2/manifest.json`、`chunks.jsonl`、`README.md`；
- `annotations/stage_two_v2/README.md`、`question.template.json`、`questions.draft.jsonl`、`questions.jsonl`；
- `evaluation/configs/stage_two_v2_*.json`；
- `tests/corpus/test_stage_two_v2_snapshot.py`、`tests/annotation/test_stage_two_v2_questions.py`；
- `docs/stage_two_v2_evaluation_report.md`。

验收至少包括：

- 所有新会议来源、许可状态、音频/转录哈希可追溯；
- chunk ID 稳定、无重复、完整文本和元数据保留；
- 语料重复导出 fingerprint 一致，旧 v1 文件哈希不变；
- 指定会议检索不跨会议，全局题可覆盖多个会议；
- 多证据 Recall@K、精确词语、speaker/source_type 元数据和无答案独立处理均有人工标签；
- dev/test 按会议隔离，近似纪要不跨 split；
- 四类检索对照使用相同 corpus/question fingerprint；
- 所有失败案例逐题记录，不通过调参或换题隐藏退化。

## 当前不能得出的结论

现有 9 个 chunk、10 道 dev 题只能证明流程和少量诊断现象，不能证明 metadata-aware BM25 的泛化收益、metadata-aware vector 的必要性、Reranker 的收益或生产会议上的拒答可靠性。尤其是 `Unknown`、`Speaker_*` 仍是转录标签，不是现实身份；相似纪要的独立来源尚需核实。上述结论必须等来源独立、按会议隔离的新语料和人工测试集完成后再判断。

## 实施顺序

1. 只读完成候选来源清单和哈希盘点，人工确认合法、来源明确的音频/纪要。
2. 先扩充真实 transcript 和结构化 segment，再纳入纪要；建立 v2 快照，不接触 v1。
3. 运行快照一致性、ID lineage 和元数据完整性测试。
4. 按会议分组设计 dev/holdout/test 候选题，完成逐题人工审核。
5. 冻结 v2 语料和问题集 fingerprint。
6. 在 v2 上分别重建四类独立基线，先复现 A/B，再决定是否评估 metadata-aware vector。
7. 仅在 holdout/test 结果和退化审查支持时，提交 metadata-aware vector 的实施提案。
