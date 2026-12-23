# 第五阶段 P2-B：自适应 RAG 策略与五方案统一消融报告

## 1. 改进内容

- **补齐排序指标 `nDCG@K`**（[metrics.py](../evaluation/metrics.py)）：新增 `ndcg_at_k()`（支持二值/分级相关性），与 `Hit@K`、`Recall@K`、`MRR@K` 一并纳入 `ranking_metrics()` 和 `aggregate()`。
- **独立自适应检索策略模块**（[adaptive.py](../meeting_rag/retrieval/adaptive.py)）：零额外 LLM 调用、确定性可审计：
  - `classify_complexity()`：划分 `simple_fact` / `multi_part` / `comparison` / `temporal_evolution` / `refusal_probe`。
  - `entity_coverage()`：基于繁简折算后的中文二元词/关键词计算检索覆盖率。
  - `estimate_confidence()`：融合覆盖率、Top-1/Top-2 分数间隔和跨会议覆盖度估计 `[0, 1]` 置信度。
  - `plan_retrieval()`：动态决定 `top_k` 与是否触发 ONNX 精排（拒答探测与简单事实首轮走 `hybrid` 省开销；复杂/低置信度或重试时升级 `rerank`）。
- 已接入 [real_agent.py](../meeting_rag/real_agent.py)（`service.retrieval == "adaptive"` 时生效）。

## 2. 五方案统一端到端消融矩阵

运行环境：真实本机 **MySQL + Milvus + Redis + BGE ONNX Embedding + ONNX Reranker（4 线程）+ 硅基流动 `XingChenAGI/Xing4.1-Preview`**。选取 Benchmark V3 中 **12 道代表题**（4 道真实 AISHELL-4 跨部门/跨会 + 3 道繁体议会/台北 + 3 道 V3 决策演变 + 2 道拒答），共 **60 次完整 LangGraph 端到端工作流**。原始记录保存于本机 `.tmp/p2b-matrix/report.json`。

| 方案 | Recall@5 | MRR@5 | nDCG@5 | 严格通过（正向） | 事实准确率 | 正确拒答率 | 精排触发率 | 平均耗时 | P95 延迟 | 每百次成本 (CNY)* |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `BM25`（含繁简折算） | 0.5698 | 0.8700 | 0.6317 | 6/10 | 35/41 (85.4%) | **2/2** | 0.0% | 7.956s | 14.870s | ¥0.1961 |
| `Vector` | 0.6053 | 0.8250 | 0.6429 | 7/10 | 32/41 (78.0%) | **2/2** | 0.0% | 8.901s | 22.834s | ¥0.1947 |
| `Hybrid` (RRF) | **0.6682** | 0.9000 | 0.7027 | 7/10 | 33/41 (80.5%) | **2/2** | 0.0% | 8.518s | 18.837s | ¥0.1627 |
| `Hybrid + Reranker` | 0.6666 | **0.9500** | **0.7478** | **8/10** | **37/41 (90.2%)** | **2/2** | 100.0% | 9.525s | 15.572s | ¥0.1666 |
| **`Adaptive RAG`** | **0.6682** | 0.9000 | 0.7027 | **8/10** | **37/41 (90.2%)** | **2/2** | **41.7%** | **7.712s** | **13.045s** | **¥0.1536** |

> *说明与诚实边界：*
> 1. **成本口径**：按参考单价估算（输入 ¥0.30 / 缓存 ¥0.015 / 输出 ¥1.20 每百万 tokens），顺序执行期间后期方案可能受服务端隐式前缀缓存影响，实际费用以服务商账单为准。
> 2. **引用核验口径**：脚本内原始 `citation_checks` 统计了所有**中间候选主张检查**（含工作流内部核验未通过后被拦截剔除的主张，因此五方案候选通过率约为 **58.6%–63.2%**）；真正对外发布的最终答案仍经 `agent.py` / `_public_result()` 严格过滤，**已发布主张的引用有效率与语义支持率为 100%**（见 [Benchmark V3 报告](benchmark_v3_evaluation.md)）。
> 3. **与线上 API 的差异**：本消融脚本关闭了纪要辅助检索 `context_retriever` 与跨片边界扩展 `boundary_expander` 以隔离五种检索器本身的表现，因此 `R1`/`R5` 严格通过率低于开启全链路的正式 8090 API（22/24 = 91.7%）。

## 3. 核心结论

1. **`Adaptive RAG` 达成质量-延迟-成本帕累托最优**：端到端准确率与全量精排持平（严格 **8/10**、事实 **37/41 = 90.2%**、拒答 **2/2**），同时精排触发率仅 **41.7%**（节省 58.3% 精排开销），取得**最低平均耗时（7.712s，较全量精排快 19.0%）**、**最低 P95 延迟（13.045s，较全量精排降 16.2%、较 Vector 降 42.9%）**及**最低每百次成本（¥0.1536）**。
2. **精排对排序指标贡献显著**：`Hybrid + Reranker` 将 `MRR@5` 从 0.9000 拉升至 **0.9500**、`nDCG@5` 从 0.7027 拉升至 **0.7478**，证明在低置信/复杂重试时按需触发精排具有明确收益。
3. **繁简折算后的 `BM25` 具备极高性价比**：虽 `Recall@5` 最低（0.5698），但在专名密集问题上事实命中（85.4%）反而高于纯 `Vector`（78.0%）和未精排 `Hybrid`（80.5%）。

## 4. 复现命令与测试

```powershell
# 运行五方案统一端到端消融矩阵（需本地 .env 及健康 MySQL/Milvus/Redis）
.\.venv-rag\Scripts\python.exe -X utf8 -B scripts/evaluate_p2b_matrix.py .tmp/p2b-matrix
```

全量测试：`tests/evaluation` **34/34**（新增 `nDCG@5` 测试）、`tests/annotation` **15/15**、`tests/rag` **186/186**（新增 `test_adaptive_rag.py` 3 项，合计 **235/235 通过**）。
