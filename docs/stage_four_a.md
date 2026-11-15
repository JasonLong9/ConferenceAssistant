# Stage Four A: Agent API and minimal UI

The optional `meeting_rag.agent_api.create_agent_app` exposes `POST
/api/agent/ask` and `GET /api/agent`. The existing legacy `/meeting/ask` route
is untouched. Production resources are injected once at startup; requests use
the compiled LangGraph through `asyncio.to_thread`, so synchronous retrieval
and model calls do not block the async event loop.

Request:

```json
{"question":"该转录 chunk 中标记为 Speaker_1 的文本是什么？","meeting_id":"real-arbitration-excerpt"}
```

The response contains `status` (`answered`, `abstained`, or `error`), answer,
failure/evidence reasons, validated citations, claim-to-citation mappings,
source metadata, retrieved IDs, retry count, and a short trace. Sources expose
chunk-level `start_time`/`end_time`; no word timestamps or speech duration are
invented. Only IDs that pass deterministic membership and non-false semantic
checks are returned as cited sources.

`GET /api/agent` is a small no-build page with optional meeting ID, question
input, request state, duplicate-submit prevention, and JSON source expansion.
It does not add streaming, memory, audio playback, or a second frontend stack.

Run the optional app with:

```powershell
python scripts/run_agent_api.py --data-dir .rag-real --port 8090
```

The script loads the existing `.env` mechanism, initializes the production
ONNX/Chroma service and DeepSeek client once, and never logs credentials.
Missing credentials or unavailable indexes prevent startup rather than being
reported as ordinary refusals. Unknown meeting IDs return 404. Internal
exceptions are logged by type only and returned as generic service errors.

Stage-three limitations remain: Q04 has a known real-effect defect, Q10 has
only safe-refusal validation, minutes meeting identity is unverified, and no
generalization evaluation was performed. API/Mock success is not human answer
acceptance.
