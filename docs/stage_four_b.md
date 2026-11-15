# 阶段四 B：可复现启动与 Mock 演示

## Mock 模式（无需凭据和会议数据）

在项目根目录运行：

```powershell
python scripts/run_agent_api.py --mock --host 127.0.0.1 --port 8090
```

打开 `http://127.0.0.1:8090/api/agent`。页面会显示 Mock Planning Meeting。Mock 数据完全虚构，不读取 `.rag-real`、`.rag-data`，不调用模型。

可触发场景：

- 普通问题（例如 `What is the mock agenda?`）：`answered`，带 `mock-chunk-001` 引用和 `0.0–11.0 秒` chunk 范围。
- 包含 `unknown`、`insufficient` 或 `不能`：`abstained`，不返回候选回答、主张或来源。
- 包含 `error`：`error`，模拟服务异常，不返回候选内容。

API 示例：

```powershell
Invoke-RestMethod http://127.0.0.1:8090/api/agent/ask -Method Post -ContentType 'application/json' -Body '{"question":"What is the mock agenda?","meeting_id":"mock-meeting"}'
```

## 真实模式

真实模式需要已准备好的生产数据目录和 `DEEPSEEK_API_KEY`，不会自动退回 Mock：

```powershell
$env:DEEPSEEK_API_KEY = '<placeholder>'
python scripts/run_agent_api.py --data-dir .rag-real --host 127.0.0.1 --port 8090
```

数据目录必须由项目既有生产索引流程准备；本项目不能假定其他环境拥有 `.rag-real` 或 `.rag-data`。历史记录显示两个目录的会议内容不同，具体可选会议应以启动后 `/api/agent/meetings` 返回为准，未经核验的会议身份不作推断。

## 三分钟演示

启动 Mock → 打开页面并选择会议 → 提交普通问题并展开来源 → 提交 `unknown` 观察拒答 → 提交 `error` 观察服务错误。页面不会展示失败候选回答或内部堆栈。

本轮自动化验证使用 API/Agent 测试替身；没有浏览器工具时，浏览器点击、截图和视觉状态仍需人工执行。Mock 演示不代表真实模型效果，Q04/Q10 的阶段三限制继续有效。

## 本机运行验收追加记录（2026-10-19）

本次仅尝试本机运行验收，没有修改应用代码，没有调用真实模型、读取生产会议数据或重跑 Q04/Q07/Q10；未覆盖历史记录。

验证环境：项目目录 `D:\ConferenceAssistant-plus`，Windows PowerShell，受限工作区命令执行环境。启动参数使用现有 `--mock` 分支；未能创建 Python 进程，因此本次无法确认 Python 运行时版本或 uvicorn 运行信息。

实际启动命令（仅尝试一次）：

```powershell
python scripts/run_agent_api.py --mock --host 127.0.0.1 --port 8091
```

执行工具在创建进程阶段报错，未返回应用退出码：

```text
CreateProcess: Rejected("Failed to create unified exec process: helper_unknown_error: setup refresh had errors")
```

该错误属于执行环境启动阻塞，不能据此判定 uvicorn、依赖或 Mock 应用本身失败。按本轮要求停止重复启动尝试。没有成功启动本次服务，因此没有可关闭的本次服务进程；也未停止其他既有进程。

| 检查项 | HTTP 状态码 | 本次实际结果 |
| --- | --- | --- |
| GET /api/agent/mode | 无 | 未执行：服务未启动 |
| GET /api/agent/meetings | 无 | 未执行：服务未启动 |
| POST /api/agent/ask：普通问题 | 无 | 未执行：服务未启动 |
| POST /api/agent/ask：unknown | 无 | 未执行：服务未启动 |
| POST /api/agent/ask：error | 无 | 未执行：服务未启动 |

本次没有以 TestClient 结果替代真实 HTTP 验证，也没有重新运行测试；此前 54/54 记录仅代表既有离线回归。没有取得实际浏览器记录或截图，以下项目保留为人工待验收：

1. 启动后打开 `http://127.0.0.1:8091/api/agent`，确认醒目的 Mock 模式说明与触发方式。
2. 确认会议下拉框出现 `Mock Planning Meeting (mock-meeting)`，选择后提交普通问题。
3. 检查请求中提示、重复提交被阻止、结束后按钮恢复；服务错误后也应恢复。
4. 展开来源，核对原文、`mock-chunk-001`、会议名、主张与引用对应关系，以及 chunk 级 `0–11 秒` 时间文案；不得解读为逐字或事件精确时间。
5. 提交 `unknown` 和 `error`，分别检查拒答与服务错误展示，失败结果不得显示候选答案、主张或来源正文，页面不得出现内部堆栈。

另实际尝试 `git diff --check`，退出码 1：PowerShell 报 `CommandNotFoundException`，Git 不在 PATH。故差异检查未通过验证，不能声称通过。本轮仅追加本文档，不作应用修复或效果结论；Q04、Q10 及其他已知效果限制保持不变。
### 人工 Mock 页面验收补充（2026-10-22）

此前本机自动化验证进程启动失败，Mock 服务未启动，未完成实际 HTTP 或浏览器验证；当时 Git 也曾不可用。后续用户在本机手动启动 `python scripts/run_agent_api.py --mock --host 127.0.0.1 --port 8091`，并访问 `http://127.0.0.1:8091/api/agent`，报告并提供三种页面场景的截图验收结果：

- 普通问题显示 `answered`，回答为 “The mock team will review the agenda on Friday.”，主张引用 `mock-chunk-001`；展开来源可见会议名、原文及 chunk 级时间范围 0–11 秒。
- 输入 `unknown` 显示 `abstained`，原因为 `insufficient_evidence`，没有显示答案、主张或来源。
- 输入 `error` 显示 `error`，原因为 `agent request failed`，没有显示答案、主张、来源或内部异常堆栈。

页面提示明确说明 Mock 使用模拟数据且未调用真实模型。验收结论：**Mock 本机启动与三场景页面演示通过，部分交互细节未验证。**这是用户人工操作及其截图报告；未执行自动化浏览器验证。

尚未验证或未留存：请求期间按钮禁用及防重复提交的动态行为；具体 HTTP 状态码和原始响应记录；全新环境从零安装依赖的复现情况。此前 `python -m unittest discover -s tests/rag` 的 54/54 通过属于历史结果，本轮没有重新运行。

Mock 演示仅验证工程展示流程，不证明真实模型效果。Q04 真实效果仍有限制，原 Q04 未通过复验；Q10 仅验证安全拒答，范围内否定回答仍未验证。独立语义检查器不保证答案绝对正确。
