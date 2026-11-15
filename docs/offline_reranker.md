# 离线 RRF + Reranker 实验

新增 `meeting_rag/reranker.py` 和 `evaluation/reranker_run.py`。使用本地 ONNX
Cross-Encoder，对 RRF 的前 N 个候选逐对计算问题与证据的相关性，比较精排前后的
Hit@K、Recall@K、MRR@K 和耗时。本功能不接入在线 Agent，不调用 DeepSeek，不修改语料或人工标签。

## 模型和依赖

使用 [BAAI/bge-reranker-base](https://huggingface.co/BAAI/bge-reranker-base) 的
[官方 ONNX 文件](https://huggingface.co/BAAI/bge-reranker-base/tree/main/onnx)。
模型为中英双语的一维相关性分类器，原始 logit 越大越相关，不是概率。下载脚本默认固定
commit `2cfc18c9415c912f9d8155881c133215df768a70`，下载约 1.11 GB 的模型及 tokenizer/config。

当前 `.venv-rag` 已具备运行依赖，无需安装 torch 或改动原音频环境。新环境可执行：

```powershell
python -m pip install -r requirements-rag-reranker.txt
```

模型准备是显式联网步骤，只访问公开模型文件，不发送会议内容：

```powershell
.\.venv-rag\Scripts\python.exe -B scripts/prepare_reranker_model.py
```

文件位于 `.rag-reranker-model/bge-reranker-base/`（已加入 Git 忽略）。可以从其他机器拷入
同样的 `config.json`、`tokenizer.json`、`onnx/model.onnx` 和下载收据。
实验运行器只从指定目录加载，不自动下载，不执行模型远程代码，缺失文件直接失败。
结果保存实际文件 SHA256、收据哈希、ONNX Runtime 版本、CPU provider、线程、batch 和截断设置。

## 先生成修正后的 RRF 基线

本次实际核验发现历史 `hybrid_01/02` 的向量候选没有 `rank` 字段，而原 `rrf_fuse`
仅读取该字段，导致向量排名贡献为零；不能把这些旧分数作为正确的双路 RRF。
现在缺失 rank 时使用候选列表的一基位置，显式 rank 必须为正整数；原始候选不会被修改。
修复有独立回归测试。历史实验保留原样，不再用旧 RRF 结果进行本实验。

首次运行使用一个尚不存在的新输出目录：

```powershell
.\.venv-rag\Scripts\python.exe -B -m evaluation.hybrid_run --output eval_runs/stage_two_v1/hybrid_rank_fixed_01
```

这一步重放保存的 vector/BM25 排名，不重新建索引。后续精排入口会核验原始语料指纹、
问题文件哈希、严格人工标注状态、问题顺序/范围、父索引指纹、候选 ID/原文/元数据，以及
重放得到的 RRF 完整排名和分数。发现历史缺陷、跨会议候选或内容漂移时停止，不静默接受。

## 运行成对实验

```powershell
.\.venv-rag\Scripts\python.exe -B -m evaluation.reranker_run --model-dir .rag-reranker-model/bge-reranker-base --output eval_runs/stage_two_v1/reranker_content_01 --input-mode content --candidate-depth 5 --repeats 5 --warmups 1
```

默认输入和模型参数：

- 冻结语料 `eval_data/stage_two_v1`，严格核验的现有问题集。
- `vector_01`、`bm25_01` 和新建的 `hybrid_rank_fixed_01`；可通过命令行覆盖路径。
- RRF 前 5 个候选；不足时保留实际数量。前后比较使用完全相同的候选池。
- `content` 模式只输入原始问题和原文，不输入标签、chunk ID、检索分数或审核信息。
- CPU、2 个 intra-op 线程、batch 4、问题与文档合计最长 512 tokens，采用 longest-first 截断。
- 先记录首次调用，再额外预热 1 次；每题重复测量 5 次，记录所有原始耗时样本。
- 同分按 chunk ID 升序；重复运行期间排名发生变化会失败，不挑选较好的重复结果。

可单独运行元数据输入消融，使用新的目录：

```powershell
.\.venv-rag\Scripts\python.exe -B -m evaluation.reranker_run --model-dir .rag-reranker-model/bge-reranker-base --output eval_runs/stage_two_v1/reranker_metadata_01 --input-mode metadata
```

`metadata` 模式在正文前附加真实的 meeting_name、source_type、speaker_id、start_time、end_time；
不附加不存在的字段，不改变原始内容，不输入会议 ID、chunk ID 或标准答案。
这是另一种输入方案，不能与纯正文实验混为一项效果结论。

## 产物与计时边界

每次成功运行在新目录原子发布两个文件；目录已存在则拒绝覆盖，失败不发布半成品：

- `results.json`：输入及模型指纹、配置、精排前后完整证据与排名、原始 RRF 分数、精排分数、
  原始排名、逐题指标和差值、分类汇总、计时样本、首次推理与模型加载时间。
- `report.md`：K=1/2/3/5 指标对照、逐题升降、耗时均值/P50/P95 和限制说明。

指标只聚合 `expected_behavior=answer`，拒答题单独记录，不作为正向指标的零分样本。
K=5 只汇总全局题，与现有评测口径一致。保留原始完整 RRF 汇总，便于发现候选截断的影响。

**耗时是检索之后的处理开销**：RRF 从已保存的两路候选重放，测量融合/候选准备，
以及精排序列化、tokenization、ONNX 推理和排序。不包含初始向量编码、向量/BM25 查询、
文件读取或网络，不能称为检索端到端延迟。模型哈希/加载不计入预热后样本，加载和首次
推理另报；预热后计时包含所有问题（含拒答诊断题）。P95 使用线性插值，重复次数较少时
不代表生产负载分布。没有混用历史总运行时间进行比较。

## 验证与适用范围

```powershell
.\.venv-rag\Scripts\python.exe -B -m unittest discover -s tests/evaluation -v
```

新增测试使用明确的合成样本和模型替身验证排序、同分、完整来源保留、输入模式、候选截断、
NaN/数量错误、语料/问题/范围/父索引漂移、拒答排除、重复计时、排名稳定性和拒绝覆盖。
测试通过不等于真实模型效果通过；真实实验结果在独立 run 目录记录。

当前冻结集只有 9 个 chunk、10 道 dev 题，无独立 holdout。精排无法找回候选池外的证据，
正文模式无法直接利用 Speaker/Unknown 等元数据；token 截断也可能丢失证据。
本实验不生成回答，不验证 Q04 的回答缺陷或 Q10 的拒答效果，不推导真实人物身份，
不据此承诺泛化收益或默认接入在线服务。

## 本机真实运行记录（2026-11-05）

已下载固定版本的官方模型，实际执行上述纯正文命令，结果保存在：

- `eval_runs/stage_two_v1/hybrid_rank_fixed_01/results.json`：修正后的双路 RRF 基线。
- `eval_runs/stage_two_v1/reranker_content_01/results.json`：完整成对实验。
- `eval_runs/stage_two_v1/reranker_content_01/report.md`：可读报告。

运行使用 Python 3.12.8、ONNX Runtime 1.31.0、CPUExecutionProvider、2 线程、batch 4、
max_length 512。10 道题每题重复 5 次，计时样本 50 个；正向指标只计算其中 9 道可回答题。
指定会议题实际有 3 个候选，全局 Q06 截取 5 个候选。两侧候选池完全相同。

| 指标 | 修正后的 RRF | RRF + Reranker |
|---|---:|---:|
| Hit@1 | 0.5556 | 0.7778 |
| Recall@1 | 0.3889 | 0.6111 |
| MRR@3 | 0.7593 | 0.8704 |
| Recall@3 | 1.0000 | 1.0000 |

Q03、Q05 的正确证据移至第一；Q09 的 MRR@3 上升约 0.1667，Q07 下降约 0.1667，
其他正向题的 MRR@3 未变。Q10 不参与这些指标，不作拒答成功结论。

融合及候选准备平均耗时约 0.0848 ms；精排额外平均 2638.8433 ms，P50 2764.5925 ms、
P95 6676.6197 ms。合计平均 2638.9282 ms。模型加载约 3455.5916 ms，首次推理约
2730.9038 ms；这些均是上述后处理口径，**不是完整检索链路延迟**。

本次只是小型 dev 集结果：Top-1 排序有收益，CPU 推理成本明显，且有退化题；不据此
默认接入在线服务。元数据模式提供入口，本次没有运行或报告其真实效果。

实验结束后复核所有输入文件 SHA256 均未变化。历史 `hybrid_01/02` 等结果未覆盖；
旧报告中将其描述为有效双路融合的结论需要结合本次发现重新解释。

验证记录：评测测试 32/32、基础 RAG 分块/版本/来源测试 9/9 通过。
尝试完整 `tests/rag` 回归时运行 56 项、5 项错误、3 项跳过，错误来自当前环境缺少
FastAPI 和 LangGraph，不能声称完整回归通过。未为本次实验安装这些无关的可选依赖。
`git diff --check` 仍报告 README 原有末尾空行，本次新增文件没有行末空白。
