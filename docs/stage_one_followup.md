# 阶段一补充验收

## 首次引用错配：已冻结，不视为已修复

`stage_one_llm_initial.json` 原样保留。固定案例位于 `tests/rag/fixtures/first_citation_mismatch.json`，包含原始问题、固定模型输出、检索 chunk、编号映射、五条事实主张、逐条人工审查、预期支持证据及精确摘录。

原始记录只保存被引用的来源，没有保存完整 Top-3。补录脚本用相同 SQLite 版本、BGE 模型和原问题重查，并核对每个原有引用的 ID 与文本完全一致；未引用的第三条结果明确标记为重建，不能声称是原始完整检索日志。fixture 已冻结，基础测试无需联网、模型生成或重建检索。

人工核对结论：

| 主张 | 编号有效 | 证据相关 | 语义支持 |
|---|---|---|---|
| 加强硒缺乏地区科普及产品推广 | 是 | 是：背景涉及补硒与产品 | 否：引用段无该行动要求 |
| 持续优化法规、国际接轨 | 是 | 是：背景涉及保健食品 | 否：引用段无该结论 |
| 多方协作完善政策 | 是 | 是：背景涉及健康中国 | 否：引用段无该行动要求 |
| 三项被明确列为结论与行动项 | 是 | 是 | 否：列表实际在另一个 chunk |
| 尾段只有宏观行动呼吁而无具体行动项 | 是 | 是 | 是：核对完整短片段 |

`meeting_rag/citation_audit.py` 重放人工标注，分别输出 number_valid、evidence_relevant、semantic_support。任一无效编号或已确认不支持即判 fail，未审查判 unreviewed。正向支持需要原文引句；来源或引句漂移会报错。这是固定案例判定器，不是通用自动语义裁判，也没有证明在线模型已不会错配。

`test_old_number_validator_accepts_but_claim_audit_rejects` 将原始固定输出交给现有 `RagService.answer`，确认它会通过编号校验，但主张审查稳定失败。新增五项测试连同原有九项共 14/14 通过。后续阶段仍需解决在线证据充分性与引用忠实度问题。

```powershell
.\.venv-rag\Scripts\python.exe -m unittest discover -s tests/rag -v
```

## 原音频环境：发现兼容问题，保留覆盖限制

原 Python：`C:/Users/<user>/AppData/Local/Programs/Python/Python39/python.exe`。torch 2.5.1+cu121、faster-whisper 1.1.1、CTranslate2 4.6.0 已安装。本次未安装或升级它们，RAG 继续使用独立 Python 3.12 环境。

直接 `import core` 未通过：setuptools 82.0.1 缺少 pkg_resources；补充进程级兼容路径后，又暴露旧 pandas 与 NumPy 的 ABI 不兼容。全局环境保持原样，在项目 `.audio-compat/` 安装 setuptools 80.9.0、pandas 2.2.3，通过 `sys.path` 仅影响验证进程。故不能声称“原环境无需准备即可直接运行”。

```powershell
python -m pip install --target .audio-compat --no-deps setuptools==80.9.0 pandas==2.2.3
python -u -c "import sys;sys.path.insert(0,'.audio-compat');from scripts.capture_real_transcript import main;main()"
```

采集脚本从现有 `test_file/河北人设仲裁需求会-1.mp3` 截取开头 60 秒，以 PyAV 解码，不需要缺失的外部 ffmpeg。音频本身与片段都保存 SHA256。CPU int8 加载仓库已有 Whisper large-v3，注入原 singleton 后调用原 `LocalWhisper.transcribe_with_timestamps`，保留原始 ASR 输出，并运行原 `PrecisionSpeakerIdentifier.identify_speakers` 与 `_format_precision_segments`。模型代理只记录原始输出，不补写文本或替换推理。

原 `core` 的显式 CPU 初始化会选择 float16，本次用已加载的 int8 singleton 兼容 CPU；没有修改旧实现。声纹异常时生成虚拟段的日志会使验证失败。无真实声纹重叠的 ASR 段改为显式 Unknown，记录旧默认 Speaker_0 被拒绝，不能声称这些段成功识别了说话人。聚类 ID 不等于人名，也未经人工身份标注验证。

原优先实现 `precision_speaker_id.SpeakerSegment` 没有 confidence，旧 ASR 包装也只返回 start/end/text。采集文件保留 avg_logprob/no_speech_prob 作为原始 ASR 指标，confidence 明确为 null，不将其冒充校准概率。

旧 core 在 import 时会打印 API Key。首次诊断运行曾触发该语句；采集脚本现抑制 import stdout，不把这条输出写入产物。旧日志行为本身尚未修改。

实际覆盖仅为音频片段解码、真实 ASR、声学聚类、最大重叠对齐及输出契约；不包括整场音频、HTTP 上传、旧纪要 API、人工说话人准确率，也不能据此宣布旧系统整体回归通过。

## 真实转录到出处

运行采集后，`output/rag_real/raw_transcript.json` 保存原始 ASR、声纹段、对齐结果、Unknown 段、原环境与覆盖说明。原始时间相对开头 60 秒片段，片段起点为 0，故与原音频时间一致。

`scripts/verify_real_rag.py` 逐一验证每个 chunk 对应哪些原始 segment，核对拼接文本、说话人和首尾时间，再实际执行 SQLite 入库、重复入库、BGE ONNX / Chroma 查询与回答。对每个 retrieved doc 和 source，逐字段与 builder 结果核对，并附上 original_segment_ids。

```powershell
.\.venv-rag\Scripts\python.exe -m scripts.verify_real_rag --question "按实际转录内容提出的问题"
```

可加 `--llm`（进程需配置 DEEPSEEK_API_KEY），在线模型调用与固定输出回归测试分开。真实示例的人工主张审查、最终数量与结果见下方记录，不能仅以编号有效当成基于证据回答已验收。

### 实际完成结果

真实 60 秒片段产生 7 条 ASR，生成 3 个 transcript chunk，6 条 ASR 匹配声纹簇，最后一条“好”无重叠并标为 Unknown。confidence 为 null；原始 ASR 指标保留。完整原始 ASR、声纹段、对齐 segment、chunk 映射、检索结果及最终出处均已归档到 `real_transcript_demo.json`，无需依赖被 Git 忽略的 output 文件查看来源。

真实 DeepSeek 问题为“根据这段转录，段校长被如何介绍？”。回答“业务比较精通的”，引用 S1 / Speaker_0 / 30.00–57.94 秒，对应 asr-0001 至 asr-0005。人工复核将最终回答拆成三条主张（业务精通、书记员原文引述、没有明确两者关系），逐条与实际来源比对，均未超出当前转录支持范围。细节见 `real_answer_claim_review.json`；这里不声称整场会议或真实身份核验完成。

最低成本旧入口冒烟在进程级兼容依赖下通过，ASR、真实声纹聚类和原对齐函数均实际执行。原环境直接导入失败仍是未解决的历史依赖问题；结果应表述为“兼容准备后，选定音频入口通过有限冒烟”，不能表述为旧系统所有功能回归通过。

固定引用错配回归已判 fail，真实新回答人工审查为支持。这两项结果分别保留，不能用后者覆盖前者。

最终测试 18/18 通过，覆盖固定错配的三层判断、真实 ASR 与声纹对齐来源、builder 重放、chunk 与检索/出处逐字段一致，以及原有入库和恢复测试。`pip check` 与 `git diff --check` 通过。
