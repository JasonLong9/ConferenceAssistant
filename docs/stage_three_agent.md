# 阶段三 A：最小会议问答 Agent

实现位于 `meeting_rag/agent.py`。`QAWorkflow` 注入现有检索器、LLM 生成器和证据检查器，不直接创建或修改索引。`build_langgraph` 在安装了 LangGraph 的环境中编译同一组节点；没有该可选依赖时，`QAWorkflow.run` 提供无额外依赖的确定性 fallback。

节点顺序为：

1. `retrieve`：调用 `retriever(question, meeting_id, top_k)`，保留检索器返回的完整 chunk 元数据。
2. `evidence_check`：要求注入的检查器明确判断证据是否足够。仅有非空结果时默认拒答。
3. `generate`：调用 `generator(question, docs)`。生成器可返回字符串，或返回带 `answer` 和 `claims` 的对象；claim 中的 `semantic_support` 只是模型输出，不能作为通过依据。
4. `citation_check`：验证引用是否存在于本次检索结果，支持将 `[S1]` 映射为本次结果的第一个 chunk。真正的语义支持必须由注入的 `semantic_checker(question, claim, doc)` 独立返回 `True`；返回 `False`、`None` 或抛出异常都按未知/不通过处理。编号有效但语义支持未知会失败，这也覆盖阶段一的首次引用错配案例。
5. `retry_or_abstain`：最多重试 2 次。初始 `top_k` 为 3，重试时依次扩大为 6、9；超过上限返回保守拒答。

`AgentState` 包含问题、`meeting_id`、检索结果、证据判断、回答、引用、重试次数、失败原因、状态和节点轨迹。轨迹只记录节点、计数、过滤条件和错误原因，避免重复记录不必要的会议原文。

离线示例：

```powershell
python scripts/demo_stage_three_agent.py
```

该示例使用 Mock 检索器、证据检查器和生成器，不代表真实模型验证。真实接入时应把 `RagService.search` 包装为 `Retriever`，把项目已有 LLM 客户端包装为 `Generator`，并提供独立的语义证据检查策略。当前测试中的语义检查器是可控 Mock，不代表真实模型或人工事实核验已经完成。
