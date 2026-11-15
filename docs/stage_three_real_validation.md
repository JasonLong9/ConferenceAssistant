# Stage Three B: Real Integration Validation

The optional adapter in `meeting_rag/real_agent.py` reuses production
`RagService` (SQLite ready snapshots, Chroma, and locally cached ONNX
embeddings). It runs the compiled LangGraph, never the fallback runner.
It does not use stage-two offline evaluation indexes or silently substitute
Mock services. The existing FastAPI `/meeting/ask` entry remains unchanged.

## Interfaces and validation boundaries

`.rag-real` contains three transcript chunks for `real-arbitration-excerpt`.
`.rag-data` contains six minutes chunks for `meeting-134939` and
`meeting-154238`. These minutes' independent real-world meeting identities
remain unverified. The validation runner copies production directories to
isolated temporary locations; it does not ingest or build a new corpus.
Chunk IDs, content, meeting scope, source type, speaker labels, and chunk
start/end times pass through the existing search interface.

The real DeepSeek JSON client uses `DEEPSEEK_API_KEY` and optional
`DEEPSEEK_API_URL`, temperature 0 and a 60-second timeout. No implicit `.env`
load or hardcoded credential is used. Embeddings use the existing local ONNX
model only, with no download or hash-embedding fallback.

Evidence sufficiency, generation, and semantic support are separate calls.
Evidence sufficiency considers whether the question can be answered, rather
than merely whether retrieval is nonempty. Generation must return atomic
claims with citations. Only those claims are rendered into the answer;
unchecked free-form answer text is discarded. The semantic checker receives
the question, claim, actual cited content and source metadata, independently
of any generator-reported support status. Supported, unsupported, and unknown
remain distinct; unknown cannot pass validation.

Citation membership and meeting scope are deterministic checks. Semantic
support remains a model judgment, potentially correlated with the generator,
and is not human acceptance. A claim requiring several documents can fail
conservatively because the current checker evaluates each cited document
separately. Answer completeness also requires human assessment.

Two retries mean an initial retrieval plus at most two retries: default
Top-K 3, 6, 9. Prior answers, claims, citations and check states are cleared
before retrieval. Tiny corpora may return the same documents at higher K.
Malformed output and service exceptions fail safely without switching to Mock.

## Commands

Dependencies follow `requirements-rag-agent.txt`. Configure the API key in the
process environment without writing it to reports. Run:

```powershell
python scripts/preflight_real_agent.py
python scripts/run_real_stage_three_agent.py `
  '该转录 chunk 中标记为 Speaker_1 的文本是什么，chunk 的时间范围是多少？' `
  --data-dir .rag-real --meeting-id real-arbitration-excerpt
python scripts/validate_real_stage_three.py `
  --output integration_runs/stage_three_b/validation_next.json
```

Use a fresh output path; the runner refuses overwrite. Normal CLI output
contains status, answer/refusal, citations, source metadata, chunk time ranges,
retry count and brief trace, without full transcript text. Detailed local
validation records retain source text for review. Windows Chroma mmap locks
require retaining disposable copies until the process exits; their paths are
recorded for subsequent manual cleanup.

The seven selected cases are Q01, Q02, Q04, Q07, Q08, Q09 and Q10. Expected
evidence/refusal inherits existing reviewed labels; every new generated
outcome still requires separate human review. Q02 and Q04 require multiple
sources. Q07's 0.0--11.0 seconds describe the chunk boundary, not continuous
speech duration or word alignment. Q10's no-answer scope is only the current
frozen excerpt, not an absolute claim about real-world knowledge.
