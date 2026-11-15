# Offline RRF + Reranker

Model fingerprint: `a05a3becde25df4c517f25068f42d7f9d97997ca0fa49089a1e9f3f107ce5fee`
Input mode: `content`; candidates: 5

| K | RRF Hit | Reranked Hit | RRF Recall | Reranked Recall | RRF MRR | Reranked MRR |
|---|---|---|---|---|---|---|
| 1 | 0.5556 | 0.7778 | 0.3889 | 0.6111 | 0.5556 | 0.7778 |
| 2 | 0.8889 | 0.8889 | 0.8889 | 0.8889 | 0.7222 | 0.8333 |
| 3 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.7593 | 0.8704 |
| 5 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |

K=5 includes global-scope questions only. Refusal questions are excluded from positive metrics.

| Stage | Samples | Mean ms | P50 ms | P95 ms |
|---|---|---|---|---|
| rrf_ms | 50 | 0.0848 | 0.0777 | 0.1262 |
| reranker_ms | 50 | 2638.8433 | 2764.5925 | 6676.6197 |
| rrf_plus_reranker_ms | 50 | 2638.9282 | 2764.6473 | 6676.7176 |

Model load: 3455.5916 ms; first inference: 2730.9038 ms.

| Question | Delta Hit@1 | Delta Recall@1 | Delta MRR@3 |
|---|---|---|---|
| Q01 | 0.0000 | 0.0000 | 0.0000 |
| Q02 | 0.0000 | 0.0000 | 0.0000 |
| Q03 | 1.0000 | 1.0000 | 0.5000 |
| Q04 | 0.0000 | 0.0000 | 0.0000 |
| Q05 | 1.0000 | 1.0000 | 0.5000 |
| Q06 | 0.0000 | 0.0000 | 0.0000 |
| Q07 | 0.0000 | 0.0000 | -0.1667 |
| Q08 | 0.0000 | 0.0000 | 0.0000 |
| Q09 | 0.0000 | 0.0000 | 0.1667 |
| Q10 | N/A | N/A | N/A |

## Interpretation limits

- Frozen stage_two_v1 is only 9 chunks / 10 dev questions; no holdout/generalization claim.
- Same truncated RRF candidate pool on both sides; missing candidates cannot be recovered.
- Saved vector/BM25 results are replayed; timing excludes embedding, initial retrieval, disk reads and networking. This is post-retrieval latency, not end-to-end retrieval latency.
- Model hashing/loading and first inference are separate from repeated warm timings; tokenization, pair scoring and sorting are included in reranker timing.
- Reranking scores are not calibrated probabilities and do not validate answer correctness or refusal behavior.
- Q10 is ranked for diagnostics only; no answer generation or safe-refusal evaluation is performed.
- Content mode cannot directly use speaker/time metadata; metadata mode is a separate controlled input variant.
- Longest-first token truncation may omit evidence beyond max_length; original full source text is preserved in results.
