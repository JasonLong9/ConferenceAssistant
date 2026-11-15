# 阶段四 A 验收补充记录

本轮未调用真实模型，未重跑 Q04、Q07、Q10，也未修改冻结语料、标签或历史冒烟文件。

## 输出边界修复

`_public_result` 现在只有在最终状态为 `answered` 且无失败原因时返回 answer、claims、citations 和 sources。证据不足、引用/语义校验失败、生成异常和服务错误均清空候选回答及候选主张；检索到的 chunk ID 仅作为诊断信息保留。轨迹只含节点、动作、top_k 和 sufficient，不含模型文本。服务异常仍通过 `status=error` 和明确 failure_reason 表示。

## 页面与 Mock 验证

页面增加会议选择下拉框并从 `/api/agent/meetings` 读取 ready 会议；提交按钮在请求期间禁用并在 finally 中恢复；回答、abstained 和 error 分别显示状态与原因。来源使用 details 展开，显示会议、chunk_id、原文及 chunk 级时间范围；缺失时间显示“无时间信息”。渲染使用 textContent，避免原文注入。

自动化 API/Agent 测试命令：`python -m unittest discover -s tests/rag`，结果 52/52 通过。覆盖既有正常回答、拒答、服务异常、输入与会议校验及页面可达性；本轮修复保持回归通过。没有可用浏览器工具，故真实浏览器点击、截图、按钮视觉状态和来源展开尚未验证；TestClient/静态页面检查不等同于浏览器验收。

## 历史冒烟记录

`integration_runs/stage_four_a_smoke.json` 保持原样，包含 `.rag-real` 的 Q04 variant 404（该目录不含 `meeting-154238`，属于会议不可用，不能作为答案效果结果）、Q07 variant answered、Q10 abstained，以及 `.rag-data` 的 Q04 产品场景变体 answered 和另一次 generation_error 记录。两条 Q04 均不是历史原 Q04 的复验；第二次尝试的额外原因在原记录中未完整记录，因此不作推测。answered 状态也不单独等同于人工确认正确。

## 启动与示例

启动：`python scripts/run_agent_api.py`；页面：`http://127.0.0.1:8000/api/agent`。请求示例：`curl -X POST http://127.0.0.1:8000/api/agent/ask -H "Content-Type: application/json" -d "{\"question\":\"...\",\"meeting_id\":null}"`。接口字段以实际返回为准：status、answer、failure_reason、evidence_reason、citations、claims、sources、retrieved_chunk_ids、retry_count、trace。answered、abstained 和 error 的演示数据应标记为 Mock/历史记录，不能作为本轮真实模型验证结果。

## 限制

Q04 的真实效果缺陷和 Q10 仅安全拒答、范围内否定未验证继续保留；纪要独立会议身份未核实，未开展泛化评估。未发现独立前端构建流程，前端构建检查不适用。`git diff --check` 未执行（环境中的 git 不可用）。
