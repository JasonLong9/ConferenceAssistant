# ConferenceAssistant 开发任务验收清单

本次复核以 `eval-audit-baseline` 的实际代码、已提交评测报告及当前正式环境为准。功能可用、评测覆盖率和生产部署是不同层面的验收结果。

| 优先级 | 开发任务 | 状态 | 可核验成果及剩余限制 |
| --- | --- | --- | --- |
| P0 | 修复编辑纪要与引用不一致 | 已实现 | 编辑时保留原始纪要，人工改写清除失效依据；历史实测矛盾内容错误引用由 1/1 降至 0/1。见 [P0 评测](p0_evaluation.md)。 |
| P0 | 实现历史版本绑定问答 | 已实现 | 原文、引用、会话历史按处理任务版本绑定，跨会议任务标识返回 404；此前版本归属 2/2。见 [P0 评测](p0_evaluation.md)。 |
| P0 | 建立独立会议评测集 | 已建立 | 公开真实中文录音及人工逐字稿、受控会议文本、预冻事实及引用标签、复现脚本。公开语料与受控情境分别报告；跨会议题和部分语义结论仍需独立人工复核。见 [P0](p0_evaluation.md)、[P2 扩展](p2_expanded_evaluation.md)。 |
| P0 | 优化决定、待办和问答完整性 | 已实现，持续优化 | 独立 10:27 录音的关键决定 2/2，7 项待办完整/部分/遗漏从 4/3/0 改为 5/2/0。最新扩展问答 11/12、事实词组 35/36。正式表决、长会和复杂多子问仍有遗漏。 |
| P1 | RAG 消融实验 | 已完成 | 真实模型四方案 44 次工作流，报告 Recall、MRR、时延、回答筛查和 token 用量；后续有正式索引上的固定混合/固定精排/自适应对照。见 [P1](p1_evaluation.md)、[P2](p2_evaluation.md)。 |
| P1 | 性能优化与成本统计 | 已完成，持续测量 | 处理阶段与模型用量收集，真实录音和检索耗时对照、精排线程优化及历史计价估算。可选专名保护合并改善术语但增加解码耗时；实际费用应以新账单及当前价格为准。 |
| P1 | CI/CD 与自动化测试 | 已补齐持续交付 | 后端回归、前端编译、离线浏览器冒烟及前端制品已有；新增由两项 CI 成功驱动的完整运行包，附文件清单及 SHA256 校验。正式环境由部署人员检查队列并部署运行包。 |
| P1 | README、架构图、部署文档 | 已完成 | README、Mermaid 架构图、示例截图、真实评测入口和 [部署指南](deployment_v2.md)，覆盖源代码和运行包方式。 |
| P2 | 跨会议知识检索 | 已实现 | 显式 2–8 场范围、权限限制、证据平衡、按需精排、来源会议及版本定位、决定变化比较；八场混合问题通过。见 [P2](p2_evaluation.md)、[P2 扩展](p2_expanded_evaluation.md)。 |
| P2 | 跨会议待办追踪与进展总结 | 已实现 | 关联组、状态/负责人/截止日期前后值、操作人、进展说明、解除和重新关联、源版本定位。正式环境已完成组 2/2，进行中组 2/2。见 [P2 扩展](p2_expanded_evaluation.md)。 |

## 此次补验

- 当前正式版的历史版本与人工改写再次验收，运行命令如下；只使用两份原创模拟版本和临时本机身份。

```powershell
.\.venv-rag\Scripts\python.exe -X utf8 -B scripts/verify_version_provenance_live.py .tmp/p0-audit-versions
```

正式 MySQL/Milvus/Redis 与真实 Xing 在本轮复验中通过七项检查：旧版本、新版本、人工改写标记、修改后版本问答、修改后最新版本问答、版本会话隔离、错误会议与任务组合返回 404。各次回答都有对应处理版本和原始行号，人工增加的四楼开放结论没有进入问答。报告 `.tmp/p0-audit-versions/report.json`，临时账号已停用。

- 通过 CI 独立交付完整运行包，或在已有前端构建的工作目录本地复现。包体只包含运行代码、配置模板、部署配置、说明文档及已构建网页，业务数据与模型权重由部署环境提供。

```powershell
.\.venv-rag\Scripts\python.exe scripts/build_delivery.py --revision local-audit --output .tmp/delivery-audit
.\.venv-rag\Scripts\python.exe scripts/build_delivery.py --verify .tmp/delivery-audit/conferenceassistant-runtime-local-audit.zip
```

本机运行包校验通过，共 67 个运行文件，ZIP 约 603 KB。解压后的包使用独立路径导入后端，确定性 HTTP 问答、前端 HTML 与 JavaScript 资源均返回正常结果，API/Worker/管理员三个启动入口均可加载。新增交付包白名单和校验回归后，后端完整测试 167/167 通过，前端生产构建通过。

远端功能提交 `eval-audit-delivery` 的 历史 GitHub Actions 验证 已完成，`backend`、`frontend`、`delivery` 三项作业均成功，`conferenceassistant-web` 和 `conferenceassistant-runtime` 制品均实际发布；完整运行包制品 包含 ZIP 及其 SHA256 校验值。

## 后续质量改进

1. 扩大真实连续会议、正式表决与长会的独立测试样本，对决定、待办和回答进行人工盲评，完善人工相关性标注及置信区间。
2. 优化中文无词表专名识别、重叠短发言和正式表决漏识，减少决定及待办遗漏。
3. 提升复杂多子问中证据已存在但部分回答缺失的覆盖率，继续跟踪正式环境延迟、模型费用和索引稳定性。
