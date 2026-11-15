# 阶段三 B 小规模验证记录

数据来自现有生产 RagService 索引的临时副本；未使用离线评测索引。

既有问题/证据的人工审核与本轮模型输出验收分开：本轮所有输出仍待人工复核。
纪要身份和相互独立性未核实；会议过滤验证只代表 meeting_id 数据边界，不代表真实会议身份核验。

| 题目 | 索引 | 实际检索顺序（ID 前缀） | 状态 |
| --- | --- | --- | --- |
| Q07 | .rag-real | 87e7dbaf, 72209e7f, 8ccd31df | blocked_llm |
| Q08 | .rag-real | 87e7dbaf, 8ccd31df, 72209e7f | blocked_llm |
| Q09 | .rag-real | 87e7dbaf, 8ccd31df, 72209e7f | blocked_llm |
| Q10 | .rag-real | 87e7dbaf, 8ccd31df, 72209e7f | blocked_llm |
| Q01 | .rag-data | 11687738, fcbedda6, d8d78bad | blocked_llm |
| Q02 | .rag-data | fcbedda6, 11687738, d8d78bad | blocked_llm |
| Q04 | .rag-data | 1789b376, a72acbc2, 360ea9bd | blocked_llm |

## Q07

该转录 chunk 中标记为 Speaker_1 的文本是什么，chunk 的时间范围是多少？

范围：`real-arbitration-excerpt`；预期：`answer`；原标注：`reviewed`。

预期证据：72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65

失败/阻塞原因：DEEPSEEK_API_KEY is not configured

回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。

## Q08

在标记为 Speaker_0 的转录片段中，说话者如何评价段校长的业务能力，又如何描述自己？

范围：`real-arbitration-excerpt`；预期：`answer`；原标注：`reviewed`。

预期证据：87e7dbaff7a0153c142fec2a8cc104a3259ac4a47ef8acf7974b39657b3d0872

失败/阻塞原因：DEEPSEEK_API_KEY is not configured

回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。

## Q09

在冻结转录中，Unknown 标签对应的文本是什么？

范围：`real-arbitration-excerpt`；预期：`answer`；原标注：`reviewed`。

预期证据：8ccd31dff1ab6cbbf1d920837f006eeaa330ab7132734050c5227e21bbcd336a

失败/阻塞原因：DEEPSEEK_API_KEY is not configured

回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。

## Q10

在冻结的 real-arbitration-excerpt 三个 chunk 中，是否提供了段校长的完整姓名？

范围：`real-arbitration-excerpt`；预期：`refuse`；原标注：`reviewed`。

预期证据：无；当前片段不提供完整姓名，不作现实世界绝对判断

失败/阻塞原因：DEEPSEEK_API_KEY is not configured

回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。

## Q01

按第一份纪要原文，列出了硒元素的哪些健康作用？

范围：`meeting-134939`；预期：`answer`；原标注：`reviewed`。

预期证据：116877389b1f74b202af4b86c269c0698f9eb0a865ddce11c6a75d41f15fc512

失败/阻塞原因：DEEPSEEK_API_KEY is not configured

回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。

## Q02

第一份纪要中，保健食品法规与安全性小节的开头句子完整表述是什么？

范围：`meeting-134939`；预期：`answer`；原标注：`reviewed`。

预期证据：116877389b1f74b202af4b86c269c0698f9eb0a865ddce11c6a75d41f15fc512, fcbedda665c61910a552039f00ecc886640567a47600b0ba2674b06e3e5ca75c

失败/阻塞原因：DEEPSEEK_API_KEY is not configured

回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。

## Q04

第二份纪要中，王忠英的发言主要涉及什么内容？

范围：`meeting-154238`；预期：`answer`；原标注：`reviewed`。

预期证据：1789b376bbb068dd8450873f26220cb95acae1ac98d88b61150a0adbb8bed93d, 360ea9bd76a91451f615ff97eff0a63bc9482dca863a0fb26eb3d807b0a7cbc2

失败/阻塞原因：DEEPSEEK_API_KEY is not configured

回答、引用、模型语义判定及重试次数：未执行时均不填造；详见同名 JSON。人工结果审核：pending。

保护文件与生产源索引前后 SHA256 一致：True。具体哈希见 JSON。

本次未检验跨两个生产目录的联合全局检索；本次有 meeting_id 的检索范围验证不等于验证了其他会议不污染全局结果。

临时索引副本保留至进程结束后人工清理，路径记录在 JSON 中。
