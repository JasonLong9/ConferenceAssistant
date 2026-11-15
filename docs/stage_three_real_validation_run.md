# Stage Three B Validation Record

Date: 2026-10-17

This record separates offline controlled tests, real production retrieval,
real LLM calls, and human acceptance. No real LLM answer is claimed.

| Command / check | Actual result |
| --- | --- |
| `python scripts/preflight_real_agent.py` | exit 0; Python 3.9, LangGraph 0.2.53, Chroma 1.5.5, ONNX Runtime 1.19.2; API key absent |
| `python -m unittest discover -s tests/rag` | exit 0; 41 tests passed |
| `python -m unittest discover -s tests/evaluation` | exit 0; 20 tests passed |
| `python -m unittest discover -s tests/annotation` | exit 0; 15 tests passed |
| `python -m unittest discover -s tests/corpus` | exit 0; 12 tests passed |
| `python scripts/demo_stage_three_agent.py` | exit 0; Mock example answered with demo-chunk |
| `python scripts/run_real_stage_three_agent.py --help` | exit 0; CLI import and help passed |
| Compiled real-adapter graph test, included in RAG tests | passed using controlled client responses, including three independent calls; not real API verification |
| `python scripts/validate_real_stage_three.py --output integration_runs/stage_three_b/validation_02.json` | exit 0; seven real local production-index retrievals; all blocked_llm |
| `git diff --check` | exit 1, CommandNotFoundException; NOT verified |

Saved environment inventory: `integration_runs/stage_three_b/environment.json`.
Saved exact retrievals and before/after hashes: `validation_02.json` in the
same directory; readable case sheet: `validation_02.md`. `validation_01.json`
is retained as an earlier run. These use copies of existing production
indexes, not frozen evaluation indexes.

All seven retrievals completed using RagService, real ONNX embeddings and
Chroma. Retrieval order below uses ID prefixes only; full IDs are in JSON.

| Case | Production source | Retrieved order | End-to-end status |
| --- | --- | --- | --- |
| Q01 | .rag-data | 11687738, fcbedda6, d8d78bad | blocked_llm |
| Q02 | .rag-data | fcbedda6, 11687738, d8d78bad | blocked_llm |
| Q04 | .rag-data | 1789b376, a72acbc2, 360ea9bd | blocked_llm |
| Q07 | .rag-real | 87e7dbaf, 72209e7f, 8ccd31df | blocked_llm |
| Q08 | .rag-real | 87e7dbaf, 8ccd31df, 72209e7f | blocked_llm |
| Q09 | .rag-real | 87e7dbaf, 8ccd31df, 72209e7f | blocked_llm |
| Q10 | .rag-real | 87e7dbaf, 8ccd31df, 72209e7f | blocked_llm |

DEEPSEEK_API_KEY was absent. No generation, semantic verdict, real graph
end-to-end success, model performance or human acceptance is reported. Empty
answers and unset retry counts in blocked cases reflect unexecuted calls.
Each case's new outcome review is pending; reviewed expectations do not imply
reviewed generated results.

The frozen manifest, chunks, draft questions, reviewed labels, stage-one
citation-mismatch fixture, and original production-index files have identical
before/after SHA256 maps (`protected_unchanged: true`). Concrete hashes are
retained in the JSON, not inferred from file timestamps. An initial temporary
copy cleanup failed due to Windows Chroma mmap locks. Retaining disposable
copies resolved the runner failure; paths remain recorded for manual cleanup
after process exit. No automatic source deletion was performed.

Remaining validation requires credentials and a reachable service, followed
by human comparison of claims, citations and completeness against original
text. Q07 timestamps must remain chunk-level; Q10 refusal is excerpt-limited.
Minutes identity remains unverified. No cross-directory union/global search
coverage or generalization conclusion is claimed. Real LLM and semantic-checker
effectiveness are unverified; pause for acceptance before the next stage.

Final direct CLI check:
`python scripts/run_real_stage_three_agent.py "测试问题" --data-dir .rag-real`
returned exit 1 with `status=blocked` and
`failure_reason=DEEPSEEK_API_KEY is not configured`. This explicitly tested
credential gating; it did not execute a real model or a compiled graph run.
A final `git diff --check` again returned exit 1 because Git was not found.
