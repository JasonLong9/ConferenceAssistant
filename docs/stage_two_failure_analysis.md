# 阶段二 E：真实失败案例与 Reranker 必要性审计

本报告只审计既有结果，不修改检索算法、配置、冻结语料、正式标签或任何基线结果。审计对象是冻结语料指纹 `ab5648cf56029bf65b8eb6f20d8525d6baecffa778cd9594005d14800b420424` 和正式问题集的 10 道 `dev` 题。

## 一致性核对

检查了 `vector_01/02`、`bm25_01/02`、`hybrid_01/02` 的 `results.json` 及 `comparison.json`。六次运行均为 10 题，问题文件 SHA256 为 `8d51228ecb314f2e8e847ca26d90dfcb6a57083fbef09ac1dc1f8a61755bdda7`，corpus fingerprint 一致。vector index fingerprint 均为 `9db7ba4b496a364cd593d365fbea356d25b67282d7be3badad22a8703ea95852`，BM25 index fingerprint 均为 `521bcde8ba205cc7d39d25f116e62a72d666445b8d2ba4fb59af0e0ebf4cdf00`。两次运行的逐题排名、分数、指标和汇总均相等；vector 与 BM25 原始两次基线也保持相等。

短 ID 对照（报告中的短前缀均对应以下完整 ID）：

- C1 `116877389b1f74b202af4b86c269c0698f9eb0a865ddce11c6a75d41f15fc512`
- C2 `fcbedda665c61910a552039f00ecc886640567a47600b0ba2674b06e3e5ca75c`
- C3 `d8d78badcfaea56977c335f4a1ccfe4a7fa82a1b690b852b02c8b4b89930a4fa`
- C4 `1789b376bbb068dd8450873f26220cb95acae1ac98d88b61150a0adbb8bed93d`
- C5 `360ea9bd76a91451f615ff97eff0a63bc9482dca863a0fb26eb3d807b0a7cbc2`
- C6 `a72acbc2cd6294d0d9e8341ef63d5fa10a9f8bed1735849fe00fcb0144d925db`
- C7 `72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65`
- C8 `87e7dbaff7a0153c142fec2a8cc104a3259ac4a47ef8acf7974b39657b3d0872`
- C9 `8ccd31dff1ab6cbbf1d920837f006eeaa330ab7132734050c5227e21bbcd336a`

Vector 结果中的 rank 按返回列表位置解释（其结果保存 distance 但未重复保存 rank）；BM25 保存 `bm25_score` 和 rank；RRF 保存两路 rank、两路原始分数、RRF score 和最终 rank。K=1、2、3 的指标均只对 `expected_behavior=answer` 计算，Q10 单独保留。

## Q03

问题：`第一份纪要“结论与行动项”栏目列出了哪些项目？`；范围为 `meeting-134939`；相关集合为 C2；预期 `answer`。

Vector 排名为 C3 (distance 0.475258)、C1 (0.553693)、C2 (0.598141)。因此 K=1、2 均零命中，K=3 命中 C2，Recall=1/1、MRR=1/3。BM25 排名为 C2 (6.160193)、C3 (4.996781)、C1 (0.855221)，K=1 已完整命中。RRF 排名与 BM25 相同，RRF 分数依次约为 0.032522、0.032002、0.031498。

C2 直接包含“结论与行动项”三条，C3 只是“健康中国战略的宏观意义与行动呼吁”的尾部，C1 是前段内容。Vector 的失败表现为语义排序没有把明确栏目所在的 C2 放在前两位；BM25/RRF 已在 K=1 解决。初步分类是**检索排序**，并非过滤或 chunk ID 错误。C2 与 C3 的长段落边界使宏观主题相似，但尚不能仅凭一次向量距离定性为切分缺陷；相关集合本身由人工确认，未发现标注错误证据。无需在本阶段改写问题或重切分。

## Q05

问题：`第二份纪要“行动项”栏目列出了哪些项目？`；范围为 `meeting-154238`；相关集合为 C5；预期 `answer`。

Vector 排名为 C4 (0.516529)、C6 (0.561695)、C5 (0.571839)。K=1、2 均未命中，K=3 命中 C5，MRR=1/3。BM25 排名为 C5 (2.906323)、C4 (2.168027)、C6 (1.222378)，RRF 与 BM25 相同，K=1 即命中，RRF 分数约为 0.032522、0.032002、0.031498。

C5 明确包含“行动项”标题及三条行动项；C4 是讨论与王忠英发言，C6 是总结尾部。Vector 把同一会议的主题块排在行动项块前，证据支持**语义排序问题**；BM25 的栏目词和行动项词使 C5 靠前。也可能受到长文本切分和标题分布影响，但没有独立实验足以证明是切分根因。没有跨会议或 ID 错配迹象。

## Q07

问题：`该转录 chunk 中标记为 Speaker_1 的文本是什么，chunk 的时间范围是多少？`；范围为 `real-arbitration-excerpt`；相关集合为 C7；预期 `answer`。

Vector 排名为 C8 (distance 0.640519)、C9 (0.745502)、C7 (0.745798)。K=1、2 未命中，K=3 才命中 C7，MRR=1/3。BM25 三个候选的 score 全为 0，按确定性 `chunk_id` 升序为 C7、C8、C9，故 K=1、2、3 都命中 C7。RRF 由于两路 rank 的贡献，排名为 C7 (0.016393)、C8 (0.016129)、C9 (0.015873)，K=1 即命中。

C7 原文为“中央电视台的新闻联播”，`speaker_id=Speaker_1`，时间为 0.0–11.0 秒。`FrozenVectorIndex` 只对 `content` 调用 embedding；`BM25Index` 只对 `chunk["content"]` 做 tokenizer，`speaker_id`、时间和其他元数据没有进入索引文本。BM25 查询含 Speaker_1，但 C7 的 content 不含该标识，所以三路 BM25 分数均为零；C7 排第一只是 ID tie-break，不是 speaker 语义命中。元数据在 BM25/RRF 返回结构中被正确保留，但查询时未参与匹配。

初步分类是**元数据未索引导致的检索问题**，但不能把它归咎于过滤或标注；C7 的人工相关 ID 和会议范围均正确。Vector 对短文本和时间问题的排序也未使用时间或 speaker 字段。当前阶段只记录这一限制，不直接改变基线输入字段。

## Q09

问题：`在冻结转录中，Unknown 标签对应的文本是什么？`；范围为 `real-arbitration-excerpt`；相关集合为 C9；预期 `answer`。

Vector 排名为 C8 (0.657526)、C9 (0.706946)、C7 (0.753658)，K=1 未命中，K=2、3 命中 C9，MRR=1/2。BM25 三个 score 同样全为 0，排名 C7、C8、C9，K=1、2 未命中，K=3 命中，MRR=1/3。RRF 排名同为 C7、C8、C9，RRF 分数约为 0.016393、0.016129、0.015873，K=3 命中。

C9 content 只有“好”，`speaker_id=Unknown`；`Unknown` 没有出现在 content 中。因此 BM25 不可能通过当前 content-only tokenizer 识别 Unknown，C9 最终靠 ID tie-break 排到第三。Vector 也只看“好”这一短文本，不能读取 speaker 元数据。元数据返回没有丢失，但没有参与查询。初步分类是**元数据未索引/查询字段与正文分离**；短文本造成的语义不充分是另一种可能，当前数据不足以区分两者的相对影响。

## Q02

问题：`第一份纪要中，保健食品法规与安全性小节的开头句子完整表述是什么？`；范围为 `meeting-134939`；相关集合为 C1、C2；预期 `answer`。

Vector 排名为 C2 (0.413560)、C1 (0.494597)、C3 (0.552495)；BM25 排名为 C2 (12.001067)、C1 (8.464130)、C3 (1.233518)；RRF 与 BM25 相同。三种方法 K=1 均命中一个相关 chunk，但 Recall=0.5；K=2 才完整召回 C1、C2，Recall=1、MRR=1。这里不是零命中，且 C1/C2 跨 chunk 的句子边界是人工标注明确要求保留的证据。

主要问题是**多证据召回深度**，不是过滤。C1 末尾的“中国”和 C2 开头的句子共同组成答案；C3 不含必要句子。Top-1 只返回一个相关块不能等同于检索失败；在 K=2 已完整命中。当前不应因该题引入 Reranker 或修改切分。

## Q04 与 Q06：多相关但非零命中

Q04 相关集合为 C4、C5。Vector K=1 命中 C4、但 Recall=0.5；K=2 命中 C4、C5，完整召回。BM25/RRF K=1 也只命中 C4，K=2 完整召回。C4 是王忠英具体内容，C5 是主题概括；这属于 Top-1 单证据，不是零命中。

Q06 相关集合为 C1、C4。Vector、BM25、RRF 的 K=1 都命中 C1，Recall=0.5；K=2 都命中 C1、C4，Recall=1。全局过滤正确，两个会议的证据均被召回；不能将 Top-1 缺少第二个会议证据称为失败。

## Q07/Q09 专项实现审计

- Vector：`evaluation/vector_index.py` 对每个 chunk 只调用 `embedding([c["content"]...])`；查询也只编码问题文本。返回时仅带 chunk_id、meeting_id、distance，RRF 再从冻结 chunk 补回元数据。
- BM25：`meeting_rag/bm25.py` 的 `self.tokens`、term frequency、document length 均来自 `chunk["content"]`；`speaker_id`、时间和 source_type 不参与 BM25。tokenizer 能保留正文中出现的 `Speaker_0`/数字，但不能凭空把 metadata 字段加入正文。
- RRF：只融合两路 rank，未把 `bm25_score` 或 cosine distance 直接相加；元数据来自冻结 chunk，字段没有发生错配。

因此 Q07/Q09 的 `speaker_id` 已正确返回，但查询字段没有进入两路索引。BM25 的全零分数及稳定 ID 排序是直接证据；Vector 对 C7/C9 的短正文排序则说明纯正文 embedding 无法利用 speaker 标签。是否应把 metadata 作为检索文本、采用字段权重或改变问题定义，属于后续实验设计，不能在本轮直接假定。

## Reranker 必要性评估

1. **RRF 相对 vector：** 在这批题上有稳定改善。总体 K=1 的 Hit/Recall/MRR 分别提升约 `+0.3333`，K=2 的 Hit `+0.2222`、Recall/MRR `+0.2778`；K=3 的 Hit/Recall 已相同，MRR 提升约 `+0.2037`。Q03、Q05、Q07、Q09 是最明显的 Top-1 排序变化。
2. **RRF 相对 BM25：** 总体和按类别汇总指标没有新增收益；RRF 在多数题上跟随 BM25 的排序。RRF 的价值在于保留两路候选并降低 vector 的明显错排，而不是在当前数据上超过 BM25。
3. **剩余问题根因：** Q02/Q04/Q06 是多证据 Top-1 深度问题；Q07/Q09 更直接地指向 metadata 未进入索引以及极短正文。Q03/Q05 是栏目/主题块的排序问题，可能与文本切分和词面匹配有关。没有证据证明这些问题单靠通用 Reranker 就能解决。
4. **样本量限制：** 只有 9 个 chunk、10 道 `dev` 题，且两份纪要主题相近、转录仅 60 秒、speaker 身份未人工核验。现有结果不足以估计 Reranker 的稳定收益，也没有足够独立失败案例支持训练或选择 Reranker。

**决策：当前暂不引入 Reranker。** 先保留这些真实失败和边界案例，扩大并平衡人工评测集，另行设计 metadata 字段检索和切分影响的受控实验；本报告不修改任何检索逻辑。

## 失败案例数量与验证命令

实际有代表性的失败题是 Q03、Q05、Q07、Q09；Q02、Q04、Q06 是多证据 Top-1 不完整但非零命中。不存在 35 个独立失败案例，不能通过重复计数凑数。

本轮执行的只读/验证命令包括：

```text
python -B -X utf8 <结果一致性脚本>
python -B -m evaluation.schema --questions annotations/stage_two_v1/questions.ai_proposed.jsonl --require-reviewed
python -B -m unittest discover -s tests/evaluation -v
python -B -m unittest discover -s tests/rag -v
python -B -m unittest discover -s tests/corpus -v
python -B -m unittest discover -s tests/annotation -v
git diff --check
```

一致性检查和四组测试均通过；`git diff --check` 无输出。冻结 manifest、chunks、正式问题标签、原始草稿和阶段一冻结案例未修改。
