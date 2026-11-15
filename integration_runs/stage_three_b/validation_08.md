# Stage Three B: Human Review Sheet

New machine outcomes below are pending human review. Prior reviewed expectations do not constitute acceptance of these answers.

Minutes identities remain unverified; do not count them as a second trusted meeting. Chunk times are only chunk boundaries.

| Case | Question / scope | Expected | Actual answer | Status / retries | Human review |
| --- | --- | --- | --- | --- | --- |
| Q07 | 该转录 chunk 中标记为 Speaker_1 的文本是什么，chunk 的时间范围是多少？ / real-arbitration-excerpt | answer 72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65 | 标记为 Speaker_1 的文本是“中央电视台的新闻联播”。 [72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65]<br>该 chunk 的时间范围是 0.0 至 11.0 秒。 [72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65] | answered / 0 | pending |

## Q07

Evidence judgment: True; 资料中 chunk_index=0 明确标记 speaker_id=Speaker_1，其文本为“中央电视台的新闻联播”，chunk_time_seconds 为 0.0..11.0，足以回答。

Failure: None

Citations: ['72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65']

Semantic checks (machine only): [{"citation": "72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65", "resolved_chunk_id": "72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65", "id_valid": true}, {"citation": "72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65", "resolved_chunk_id": "72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65", "id_valid": true, "semantic_support": true, "claim": "标记为 Speaker_1 的文本是“中央电视台的新闻联播”。"}, {"citation": "72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65", "resolved_chunk_id": "72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65", "id_valid": true, "semantic_support": true, "claim": "该 chunk 的时间范围是 0.0 至 11.0 秒。"}]

### Actual retrieved source text (local review only)

Chunk `87e7dbaff7a0153c142fec2a8cc104a3259ac4a47ef8acf7974b39657b3d0872`; source `transcript`; speaker `Speaker_0`; meeting `real-arbitration-excerpt`; chunk time 30.0..57.94

不知道刚才他开群里回了个信
这个是我们段校长
他是业务比较精通的
我这来的晚属于门外汉
他们都是我们书记员

Chunk `72209e7fd57cc55ee0b4b44ec55f78163d1a134b59a803f546d4c89cc529ca65`; source `transcript`; speaker `Speaker_1`; meeting `real-arbitration-excerpt`; chunk time 0.0..11.0

中央电视台的新闻联播

Chunk `8ccd31dff1ab6cbbf1d920837f006eeaa330ab7132734050c5227e21bbcd336a`; source `transcript`; speaker `Unknown`; meeting `real-arbitration-excerpt`; chunk time 57.94..59.94

好

Human checklist: compare each claim with its cited text; check completeness, meeting scope, speaker-label/identity distinction and chunk time semantics. For Q10 verify excerpt-limited refusal only. Do not copy model support verdicts into human acceptance.

Protected before/after SHA256 identical: True. Exact hashes and model-call events are in the adjacent JSON.
