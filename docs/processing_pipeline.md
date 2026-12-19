# Durable Processing Pipeline

## Meeting detail and minutes

For MySQL and Milvus use `python scripts/run_agent_api.py --data-dir .rag-milvus` alongside `python scripts/run_processing_worker.py`. Run both from the same project root with the same storage path. Keep the previous Chroma directory separate. Rebuild the web client with `npm run build` from `frontend`.

Configure the worker in the untracked local `.env` and restart after changes.

| Setting | Effect |
| --- | --- |
| `CONFERENCE_MODEL_MODE=xing` | Select `XingChenAGI/Xing4.1-Preview` at SiliconFlow for notes and Q&A. To switch back to Qwen3.5-4B, set `CONFERENCE_MODEL_MODE=siliconflow` and restart both the API and the worker. The two modes share `SILICONFLOW_API_KEY`. |
| `CONFERENCE_MODEL_MODE=siliconflow` | Use `Qwen/Qwen3.5-4B` for automatic notes, regeneration, answers and citation validation. Set `SILICONFLOW_API_KEY` in the ignored local `.env`. Restart both services after changing the key. No fallback to another cloud provider. |
| `CONFERENCE_ASR_DEVICE=auto` | Prefer CUDA with half precision. Fall back to CPU int8 when unavailable. Set `cpu` to force CPU. |
| `CONFERENCE_ASR_PRELOAD=1` | Load Whisper when the long-running worker starts, before accepting jobs. |
| `CONFERENCE_SPEAKER_CENTERED_THRESHOLD=0.12` | Tune the centered cosine threshold for long, multi-speaker recordings. Larger values can distinguish short-lived speakers but may split one speaker into multiple groups. The default is unchanged; the short or single-speaker raw-cosine path is unaffected. |
| `CONFERENCE_ASR_GAP_MODEL`, `CONFERENCE_ASR_GAP_TOKENS` | Optional local SenseVoice ONNX model and tokens file. When both are configured, recheck long voiced gaps, and admit short voiced gaps of 1.5–8 seconds only when both decoders agree. Recheck sparse or low-confidence spans against both decoders. Recovered passages retain their audio intervals and `recovered_from_gap` provenance. Corrected rows retain `asr_original_text`. Both settings are empty by default. |
| `CONFERENCE_ASR_OVERLAP_MODEL` | Optional local Pyannote segmentation-3.0 ONNX model, used with the gap decoder. Detect short overlapping speech and append a brief confirmation only when both local decoders agree; preserve all original rows and mark the new row `recovered_from_overlap`. The speaker of the recovered word remains unknown. |
| `CONFERENCE_AI_MINUTES=1` | Send numbered transcript passages to the configured model to generate Chinese notes. With the local gap model enabled, also review short homophone alternatives from the two local audio decoders in context. The model only selects existing alternatives and cannot construct replacement text. Enable only when allowed to share the submitted material. Public mode uses the DeepSeek configuration. Private mode requires `CONFERENCE_MODEL_MODE=private` and the configured private endpoint and key. |
| `CONFERENCE_LOCAL_HIGHLIGHTS=1` | Use cached BGE embeddings to select excerpts when generated notes are unavailable. If this also fails, keep the original opening lines. |

The meeting library loads the latest successfully processed upload by meeting name. Keep the original inputs and results with the database backups. Audio playback uses authenticated `GET /api/process/tasks/{task_id}/audio`. The browser downloads the authorized media into a temporary object URL and releases it when leaving the page. Large files may take time to load.

The result includes `summary_kind` (`ai`, `highlights`, `extract` or `custom`) and, when available, `minutes` containing zero-based references to transcript segments. Users with meeting-wide read and upload access can request AI notes for an existing transcript via `POST /api/process/tasks/{task_id}/minutes`. This explicit action sends the text to the configured model. Completed AI notes are reused by default; `?regenerate=true` explicitly generates a new set of notes and preserves the existing set if any batch is incomplete or the model fails. Questions remain grounded in original material.

The first-batch pipeline accepts microphone recording sessions and WAV/MP3/M4A/MP4/WebM or UTF-8 text uploads. Recording chunks are acknowledged only after SQLite metadata and an atomically renamed file exist. The API never waits for transcription; it returns a durable task ID.

Install the optional API dependencies in PowerShell:

```powershell
python -m pip install -r requirements-rag-agent.txt
```

Start the API and the single worker in separate terminals:

```powershell
python scripts/run_agent_api.py --host 127.0.0.1 --port 8090
python scripts/run_processing_worker.py
```

Open `http://127.0.0.1:8090/api/agent`. The page supports UTF-8 text/audio/video upload and browser microphone recording. Recording is microphone-only; system or remote meeting audio is not implied. Polling displays the persisted stage and progress. The worker can process one task and exit for deterministic checks:

```powershell
python scripts/run_processing_worker.py --once
```

The API process owns online indexing: it claims persisted index jobs, calls its injected `RagService` in a thread, verifies a search result, and only then changes `index_status` to `ready`. The worker leaves indexing pending. An explicit offline maintenance entry is retained for repair/bootstrap only: stop the API first, then run `python scripts/run_processing_worker.py --rag-data-dir .rag-real --offline-index`; never use this mode concurrently with the API. Existing Agent and Mock endpoints remain separate, and processing failures never fall back to Mock results.

The task database stores queue state, lease, attempts, checkpoints, errors and result paths. A short `BEGIN IMMEDIATE` claim prevents two workers from taking the same queued row. A filesystem PID lock prevents a second local worker; stale locks are recoverable after the old process exits. Failed tasks are retried once, then marked failed. Input files and result JSON are written through temporary paths and atomic rename. This is a single-machine worker, not a distributed exactly-once scheduler.

Recording finalization has a renewable 60-second lease. After an interruption, submit the same finalize request once the lease expires. Each attempt uses private temporary paths. Before renaming the output and queuing the task, the database checks the owner and expiry under a write lock. Repeating a completed request returns the original task ID.

Each API indexing attempt uses a renewable lease with a unique owner. Vector data is staged under a snapshot and verified before publication. In the MySQL profile, the publication transaction checks the lease and commits both the visible meeting snapshot and the successful index job. The API serializes active writes to the same meeting. Status and SSE use the index job row, and the result API overlays that state onto the immutable processing result. In the SQLite compatibility profile the two databases commit separately, so a process crash between the two commits can require replay of the same snapshot.

The current processor reuses `core.LocalWhisper` lazily for audio and requires `ffmpeg` on PATH for video audio extraction. Text inputs retain line locations and do not receive fabricated timestamps. Without a model callback it produces a deterministic local extraction summary; this is not represented as an LLM-quality summary. A model-backed callback can be configured separately when real summary generation is authorized.

Audio files now receive a persisted plan before recognition. The plan records input SHA-256, ASR/config version, strategy version, segment IDs, core time ranges and overlap decode ranges. Each completed segment is written to the task checkpoint before the next segment starts; a restarted worker reuses only checkpoints with matching input and configuration and processes missing segments. Overlap output is assigned to one core half-open interval, preserving global offsets while keeping segment-local speaker labels separate. The model is obtained through the existing `WhisperModelSingleton`, so one worker reuses one loaded model. This is segment-level recovery, but not a claim of strict exactly-once execution or arbitrary-position recovery after every possible filesystem failure.

For Windows, the processor accepts `FFMPEG_PATH` and `FFPROBE_PATH` when FFmpeg is installed but not on `PATH`. Missing tools or undecodable media are classified as permanent processing errors and are not blindly retried. A real WAV generated in an isolated directory was split with the installed FFmpeg toolchain, probed for duration, and fully decoded; this validates the media tool path, not Whisper accuracy or browser recording.

## Enterprise privacy and model modes

The data path is: recording or uploaded file -> local ASR or video audio extraction -> persisted transcript -> local deterministic summary (or an explicitly configured summary callback) -> embedding and Chroma retrieval -> evidence check -> answer generation -> semantic check. Uploaded inputs, transcripts, summaries and task state remain under the configured processing storage and SQLite paths. The online API process is the only process that opens the embedded Chroma directory for normal indexing and querying; the worker leaves an index job pending. The `--offline-index` worker option is a mutually exclusive maintenance operation and requires the API to be stopped.

`CONFERENCE_MODEL_MODE=mock` is an offline demonstration and sends no model request. `public` uses the explicitly configured DeepSeek-compatible public endpoint and sends the question plus retrieved evidence to that service. `private` requires an administrator-provided `CONFERENCE_MODEL_URL` and `CONFERENCE_MODEL_API_KEY` and does not fall back to public credentials, Mock, or another endpoint when configuration or transport fails. A server-local filesystem does not by itself mean data stays inside the company network; public model mode is an outbound data path.

Default logs should contain task ID, stage, duration and error type only. They must not contain full transcript text, raw request bodies, model responses or credentials. Model and data directories are supplied by configuration; Windows paths are not part of application logic. Before an enterprise handoff, confirm the server OS, CPU/GPU, memory, model endpoint and network policy. Browser microphone recording requires a trusted HTTPS security context when accessed from another machine; the UI should distinguish insecure context, permission denial and missing devices. Until user and meeting ownership checks are implemented, this development service must not be exposed as a multi-user enterprise system.

The current implementation does not claim complete enterprise privacy validation, real browser media validation, arbitrary-position audio resume, or deployment on a customer server. PDF/DOCX parsing, OCR, real-time transcription, access audit, backup/restore and permissions remain later batches.

## Optional Redis retrieval cache

With a Redis instance available, install the optional client and start the Agent API from the project root:

```powershell
python -m pip install -r requirements-rag-redis.txt
$env:CONFERENCE_REDIS_URL = 'redis://127.0.0.1:6379/0'
$env:CONFERENCE_REDIS_TTL_SECONDS = '300'
python scripts/run_agent_api.py --data-dir .rag-real --port 8090
```

The URL enables caching in real mode. The TTL defaults to 300 seconds. Redis stores ranked chunk IDs and vector distances. Each hit reads the evidence text and metadata from SQLite and checks that the chunks belong to the currently visible snapshots. The key hashes the database identity, embedding, query, meeting scope, Top-K, ready snapshot versions and the effective set of authorized meetings. Publishing a new version or deleting a meeting changes the applicable keys immediately. Redis expires unused keys by TTL. Connection or command failures fall back to vector search, and the cache pauses Redis requests for five seconds before retrying.

The HTTP API currently has a shared access scope. When integrating server-side authorization, pass its effective meeting ID set to `RagService.search(..., allowed_meeting_ids=...)`. The same set constrains both cache hits and fresh vector searches. The request's `meeting_id` selects a meeting within that scope.

See the [real Redis integration record](redis_cache_validation.md) for a reproducible instance test and measured hit and miss latency.

## Segment recovery validation (2026-10-23)

The isolated processing tests now exercise a persisted per-audio-segment plan and
checkpoint: a worker crash after segment 0 is recovered by a new worker that
reuses segment 0 and recognizes only segment 1. The same suite verifies that a
short lease is renewed during a slow segment, a confirmed dead worker can be
reclaimed after its lease expires, an old worker cannot update or finish after
ownership changes, and input/ASR configuration changes invalidate prior
checkpoints. The current run passed 14/14 processing tests and 72/72 tests in
the full offline suite. These are deterministic task-mechanism tests; they do
not measure real long-recording recognition quality, memory use, or throughput.

The installed FFmpeg toolchain was found at
`D:\\ffmpeg-master-latest-win64-gpl-shared\\bin` and validated in an isolated
directory by generating a two-second WebM, probing it, and fully decoding it
(about 2.008 seconds). `FFMPEG_PATH` and `FFPROBE_PATH` can point to those
executables when they are not on `PATH`.

Browser MediaRecorder acceptance remains a separate manual check. The
automated suite does not claim a real microphone recording, ASR, summary,
embedding, or Chroma retrieval result. To perform that check, start the API and
worker in separate terminals, open `http://127.0.0.1:8090/api/agent`, enter a
temporary meeting ID, record 20-30 seconds of non-sensitive speech, stop, and
wait for the task status. Report the task ID and the displayed final stage;
the stored recording must then be checked with `ffprobe`/full decode before any
ASR or indexing result is described as verified. Remote-machine microphone use
requires a client-trusted HTTPS context.
