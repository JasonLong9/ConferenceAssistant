# 人工标注工作区：尚无正式标签

冻结语料是 `eval_data/stage_two_v1/`，指纹为 `ab5648cf56029bf65b8eb6f20d8525d6baecffa778cd9594005d14800b420424`。不要改 manifest 或 chunks，也不要重新切分或生成 ID。

打开 `workbook.html` 逐条阅读全部原文。工作表展示 9 个 chunk 的完整 ID、会议、来源、说话人及秒数范围；null 表示没有来源信息，不是 0 秒。HTML 已转义，文本不删改。笔记框不会自动保存；实际标注请写到 JSONL。

`question.template.json` 仅是字段模板。`questions.draft.jsonl` 已录入用户提供的 Q01–Q10 候选问题，全部为 needs_review，尚有零条正式人工标签。完整证据 ID 是按冻结语料展开的初步定位，answer/refuse 也只是待审查提案，不是 ground truth。没有代替你确认相关性或语义支持。

Q02 保留跨相邻块的证据提案；Q06 为全局问题，必须检查全部9块，分别保留硒/锡原文。Q04 的第二块也有王忠英发言概括，是否需要补为相关证据待人工决定，当前相关集合仍沿用用户提案。Q10 仅为无答案候选，需读完真实转录范围内全部3块确认。所有 reviewer、review_notes、reviewed_chunk_ids 保持空白，split 未分配，limitations_acknowledged=false，避免伪造人工审查。

## 填写步骤

1. 人工提出可在资料范围内核查的问题，为每题分配唯一 ID。将模板复制为对象，每个对象在 JSONL 中占一行；不要把多行 pretty JSON 直接粘进 JSONL。
2. `meeting_id=null` 表示全局，必须读完全部 9 个 chunk；指定会议时必须读完该会议全部 chunk，相关 ID 和已读 ID 都不得越过该范围。
3. `relevant_chunk_ids` 填所有已知相关证据，可有多个。对相似纪要分别检查，不能因第一条能回答而漏标另一条。相关性标准应是支持问题所需事实，不是仅出现相似词。不同会议的近似表述是否支持同一问题需要人工判断。
4. 用 `reviewed_chunk_ids` 记录逐条实际通读过的范围。标为 reviewed 前必须覆盖全部范围；验证器仅核对列表，不能验证你是否真的读过。
5. 有答案设 `expected_behavior=answer` 并填写证据；无答案设 `refuse`、category=unanswerable、相关集合为空，并在 `evidence_missing_notes` 写明当前范围缺少什么、如何通读核查。结论只适用于冻结资料，不代表整场会议或现实中无答案，不能以一次检索没找到作依据。
6. 暂不能确定时保持 draft/needs_review、`expected_behavior=undetermined`、相关集合为空；在 uncertainty 与 uncertainty_notes 写明歧义。也可保留待核验 answer/refuse 提案，但不得标成 reviewed。用 similar_content_notes 记录相似纪要可能混淆之处。
7. 真正人工核验后才能填 reviewer、review_notes，确认 uncertainty=none、limitations_acknowledged=true，选定 dev 或 holdout，再手工设置 reviewed。schema 验证成功不代表标签事实正确。

当前限制必须考虑：仅 9 个 chunk；两份纪要主题相近，独立会议来源未核实；唯一真实转录只有 60 秒，有 Unknown 发言人；自动聚类 ID 不是人名；ASR 与纪要可能有错误；纪要没有精确时间和说话人。未确认的归属和时间不要当成标签事实。

类别支持 single_fact、exact_keyword、semantic_paraphrase、speaker_attribution、multi_chunk、cross_meeting、unanswerable、source_conflict、time_location、meeting_filter。cross_meeting 必须为全局范围；可回答多证据题应标齐相关 chunk。缺少适合某类的真实问题时不必凑题数。

## 命令

```powershell
# 从原始冻结 JSONL 生成完整工作表，不写语料文件；已存在时只接受相同内容
.\.venv-rag\Scripts\python.exe -B -m scripts.prepare_annotation_workbook

# 草稿结构与范围检查（候选可通过，但 formal_ready=false）
.\.venv-rag\Scripts\python.exe -B -m evaluation.schema --questions annotations/stage_two_v1/questions.draft.jsonl

# 人工填写后的严格检查；空集、草稿、不确定标签都失败
.\.venv-rag\Scripts\python.exe -B -m evaluation.schema --questions annotations/stage_two_v1/questions.draft.jsonl --require-reviewed

.\.venv-rag\Scripts\python.exe -B -m unittest discover -s tests/annotation -v
```

schema 文件为 `evaluation/question.schema.json`；`evaluation/schema.py` 还会验证冻结 JSONL 哈希、corpus fingerprint、证据存在性、题号去重、范围和状态一致性。依赖使用隔离环境已有 jsonschema，没有新增安装。正式标签确认前不运行向量基线或计算指标。

## 本轮数据校验记录

以下空草稿验证为 B 工具链建设时的历史记录。当前已填入10道用户候选题，需重新校验候选文件；不能把历史空集结果作为当前候选状态。

工作表生成命令已执行，输出 9 个完整 chunk、labels_created=0。空草稿校验结果 valid=true、question_count=0、formal_ready=false；严格 `--require-reviewed` 命令按预期返回退出码 1，提示正式标注集不可为空。生成与校验前后对 manifest.json、chunks.jsonl、固定错配 fixture 及现有 docs/*.json 逐文件比对 SHA256，全部保持不变。

仍需人工完成：提出真实问题、选择类别和 dev/holdout，通读范围内所有 chunk，核对全部相关证据、无答案与歧义，填写审查者和说明。工作流测试中的构造标签仅验证规则，不会写入草稿或作为 ground truth。
