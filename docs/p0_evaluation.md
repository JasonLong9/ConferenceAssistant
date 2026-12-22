# P0 可信问答与独立会议评测

评测日期 2026-12-20。基线为 Git `eval-p0-baseline`，最终代码含人工纪要来源隔离、版本专属检索、决定去重和待办缺口复核。Xing4.1-Preview、实际 FastAPI HTTP、独立处理 Worker、本机 BGE 混合检索及 GPU 语音处理均参与实测。生产 Docker/API 初始未运行，使用隔离 SQLite/Chroma 数据目录和临时开发令牌。本次没有验证 MySQL/Milvus/Redis 容器配置或账号密码登录。

后续正式环境七项版本和编辑来源隔离复验结果见 [开发任务验收清单](acceptance_checklist.md)。

## 样本和方法

| 样本 | 内容 | 用途 |
| --- | --- | --- |
| `eval_data/p0_independent_meetings.json` | 两场原创模拟会议、16 个发言轮次 | 3 个决定事实、7 项待办、8 个问答，双版本及人工改写回归 |
| `eval_data/p0_aishell_holdout.json` | [AISHELL-4](https://huggingface.co/datasets/AISHELL/AISHELL-4) 官方测试会议 S_R004S03C01，1700 至 2327.119 秒（10:27，三人） | 2 个明确管理决定、7 项会后交办、2 个建议/旧进展负对照、4 个问答、人工逐字稿 CER |
| 既有公开表决片段 | OpenFormosa 三段 47.656 秒拼接 | 无本次新表决的负对照、音频 HTTP Range 和时间引用 |

两场原创会议与 AISHELL-4 这段音频均未用于历史提示词调参。三轮独立录音实验使用同一份单声道 WAV，SHA256 为 `cc10cde8e5d9c4847a6cf5186dede5f015991f794da825c8ac682dfb53aef839`。人工逐字稿只用于离线比对，系统实际接收音频。第三轮缺口复核针对第二轮发现的漏项开发，所以第三轮结果属于该样本上的回归，后续仍需新的独立语料确认泛化。

### 功能准确性

| 指标 | 基线 | 最终 |
| --- | ---: | ---: |
| 双版本概览正确归属 | 1/2 | 2/2 |
| 人工改写矛盾原文时仍带错误引用 | 1/1 | 0/1 |
| 原创样本决定事实覆盖 | 3/3 | 3/3 |
| 原创样本待办事实覆盖 | 7/7 | 7/7 |
| 原创样本正式表决票数写入纪要 | 未保留 | 两组票数均保留 |
| 原创样本问答关键词或正确拒答 | 8/8 | 8/8 |
| 原创样本引用文字出现在转写 | 11/11 | 11/11 |
| 独立录音决定重点事实覆盖 | 2/2 | 2/2 |
| 独立录音待办完整 / 部分 / 缺失（7项） | 4 / 3 / 0 | 5 / 2 / 0 |
| 独立录音待办条目数 | 9 | 8 |
| 独立录音问答关键词或正确拒答 | 4/4 | 4/4 |
| 独立录音引用文字出现在转写 | 19/19 | 18/18 |
| 独立录音 CER（NFKC、不计标点和空格） | 22.963% | 22.963% |
| 公开表决负对照虚构新决定数 | 0 | 0 |

真实 Chrome 验收通过临时令牌登录、人工补充标记、由历史详情页发问、原文行定位高亮、音频引用跳转及播放时间匹配，0 个 JavaScript 异常。音频接口 Range 请求返回 HTTP 206 和指定的 64 字节。不同会议的 task_id 组合返回 404，历史会话按版本隔离。

最终后端回归 122/122 通过（16.416 秒）；前端 TypeScript 检查及 Vite 构建通过。既有短租约时序测试在部分运行中出现过超时，单独复测及最终完整回归通过。

人工逐项核查以清单中的事实为单位，合写或拆写均可；全部必要信息存在才计完整，文字识别产生的关键语义偏差计部分。独立录音基线的方案整理、巡查、问题原因说明为部分命中，最终的方案整理与巡查仍不完整，问题原因说明及及时汇报均保留。第一次优化一度遗漏部门间合作，最终缺口复核恢复安排。剩余瑕疵包括 ASR 将“规整”“巡查”等识别错误、最后一处员工培训语句存在不可靠转写引发的“维护”措辞。待办条目数降低包含合并及分类变化，不能单独作为精确率。关键词通过和原文匹配只是可重复筛查指标，不能代替逐条语义支持判断或代表所有会议的正确率。

### 性能

单位秒，阶段按轮询首次发现状态估计。

| 指标 | 基线 | 最终 |
| --- | ---: | ---: |
| 原创会议 A 上传至索引 | 6.977 | 12.261 |
| 原创会议 B 上传至索引 | 6.991 | 12.760 |
| 原创 8 题平均问答 | 2.103 | 1.972 |
| 独立录音上传至索引 | 104.912 | 170.082 |
| 独立录音转写阶段 | 51.28 | 93.27 |
| 独立录音发言人阶段 | 19.78 | 45.66 |
| 独立录音纪要阶段 | 30.26 | 29.16 |
| 独立录音索引阶段 | 2.91 | 1.02 |
| 独立录音 4 题平均问答 | 4.014 | 4.727 |
| 既有47秒音频上传至索引 | 63.850 | 32.141 |
| 既有47秒录音 CER | 14.29% | 14.29% |

本轮未修改 ASR 或声纹模型。两段音频转写内容的误差不变，处理耗时受启动、GPU/CPU 负载和网络等影响，不能把单次时间差归因于代码提速。原文短文本增加独立纪要复核，处理耗时有所增加。

## 复现

在本机已有模型、Xing 环境变量和依赖的情况下，使用 `scripts/evaluate_p0_live.py`。输出目录须位于忽略的 `.tmp/`，不会修改正常会议库。脚本使用当前工作树，也支持 `--baseline-ref $(git rev-parse eval-p0-baseline)` 在隔离进程中加载上轮 API、纪要和问答代码。

```powershell
.\.venv-rag\Scripts\python.exe -X utf8 -B scripts/evaluate_p0_live.py .tmp/p0-synthetic-retest
ffmpeg.exe -ss 1700 -i .tmp/p0-aishell-holdout/S_R004S03C01.flac -t 627.119 -af 'pan=mono|c0=c0' -ar 16000 -acodec pcm_s16le .tmp/p0-aishell-holdout/closing-10m27s.wav
.\.venv-rag\Scripts\python.exe -X utf8 -B scripts/evaluate_p0_live.py .tmp/p0-holdout-retest --holdout eval_data/p0_aishell_holdout.json --audio .tmp/p0-aishell-holdout/closing-10m27s.wav --reference .tmp/p0-aishell-holdout/S_R004S03C01.TextGrid
.\.venv-rag\Scripts\python.exe -X utf8 -B scripts/score_p0_eval.py .tmp/p0-synthetic-retest/report.json .tmp/p0-holdout-retest/report.json
```

音频与人工 TextGrid 的公开下载地址见清单。Chrome 回归可在同一运行器加 `--browser --audio <公开表决音频路径>`，已有隔离报告可用 `--browser-existing` 复查。需先构建 React 前端并安装 playwright-core 与 Chrome，默认读取本机 `.tmp/ui-check/node_modules/playwright-core`，可通过环境变量 `P0_PLAYWRIGHT_MODULE` 指定实际位置。

本机原始报告与截图路径为 `.tmp/p0-baseline/`、`.tmp/p0-final/`、`.tmp/p0-holdout-baseline/`、`.tmp/p0-holdout-final/`、`.tmp/p0-holdout-gap/`。未上传录音、逐字稿、模型缓存、账号凭据或问答原始结果。
