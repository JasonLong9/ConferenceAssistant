"""Read-only, deterministic corpus export. Never initialize source services."""
import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path


EXPECTED = {".rag-data": {"meeting-134939": 3, "meeting-154238": 3},
            ".rag-real": {"real-arbitration-excerpt": 3}}
FIELDS = ("chunk_id", "meeting_id", "meeting_name", "content", "source_type",
          "chunk_index", "source_version", "speaker_id", "start_time", "end_time")


class CorpusError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def tree_hashes(path):
    path = Path(path)
    return {p.relative_to(path).as_posix(): file_hash(p)
            for p in sorted(path.rglob("*")) if p.is_file()}


def read_source(path):
    path = Path(path)
    db_path = path / "chunks.sqlite3"
    if not db_path.is_file():
        raise CorpusError(f"missing source SQLite: {db_path}")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        identity = db.execute("SELECT value FROM settings WHERE key='embedding'").fetchone()
        if not identity:
            raise CorpusError(f"missing embedding identity: {path}")
        meetings = [dict(r) for r in db.execute(
            "SELECT * FROM meetings WHERE ready_version IS NOT NULL ORDER BY meeting_id")]
        chunks = []
        for meeting in meetings:
            rows = [dict(r) for r in db.execute(
                "SELECT * FROM chunks WHERE meeting_id=? AND snapshot=? ORDER BY source_type,chunk_index,chunk_id",
                (meeting["meeting_id"], meeting["ready_version"]))]
            if not rows:
                raise CorpusError(f"ready snapshot has no chunks: {meeting['meeting_id']}")
            if len({r["source_version"] for r in rows}) != 1:
                raise CorpusError(f"mixed source versions: {meeting['meeting_id']}")
            for row in rows:
                missing = set(FIELDS) - row.keys()
                if missing:
                    raise CorpusError(f"missing fields {sorted(missing)} in {row.get('chunk_id')}")
            chunks.extend(rows)
    return identity[0], meetings, chunks


def merge_chunks(groups):
    merged = {}
    for rows in groups:
        for row in rows:
            key = row["chunk_id"]
            if key in merged:
                differences = [k for k in set(merged[key]) | set(row) if merged[key].get(k) != row.get(k)]
                raise CorpusError(f"duplicate chunk_id {key}; conflicting fields={sorted(differences)}")
            merged[key] = row
    return sorted(merged.values(), key=lambda r: (r["meeting_id"], r["source_type"], r["chunk_index"], r["chunk_id"]))


def validate_collection(collection, meetings, chunks):
    differences = []
    dimensions = set()
    for meeting in meetings:
        snapshot = meeting["ready_version"]
        expected = {r["chunk_id"]: r for r in chunks if r["snapshot"] == snapshot and r["meeting_id"] == meeting["meeting_id"]}
        result = collection.get(where={"snapshot": snapshot}, include=["documents", "metadatas", "embeddings"])
        ids = result["ids"]
        if len(ids) != len(set(ids)):
            differences.append(dict(meeting=meeting["meeting_id"], error="duplicate vector IDs"))
        actual = set(ids)
        if actual != set(expected):
            differences.append(dict(meeting=meeting["meeting_id"], missing_ids=sorted(set(expected)-actual), extra_ids=sorted(actual-set(expected))))
        for i, chunk_id in enumerate(ids):
            if chunk_id not in expected:
                continue
            row = expected[chunk_id]
            metadata = result["metadatas"][i] or {}
            for field in FIELDS + ("snapshot",):
                value = result["documents"][i] if field == "content" else metadata.get(field)
                if value != row[field]:
                    differences.append(dict(chunk_id=chunk_id, field=field, sqlite=row[field], chroma=value))
            vector = result["embeddings"][i]
            dimensions.add(len(vector))
    if differences:
        raise CorpusError("SQLite/Chroma differences: " + canonical(differences))
    if len(dimensions) != 1:
        raise CorpusError(f"inconsistent vector dimensions: {sorted(dimensions)}")
    if next(iter(dimensions)) != 512 or (collection.metadata or {}).get("hnsw:space") != "cosine":
        raise CorpusError("unexpected collection vector dimension or distance metric")
    return dict(dimension=next(iter(dimensions)), collection_name=collection.name,
                collection_metadata=collection.metadata, collection_configuration=collection.configuration)


def verify_vectors(source, identity, meetings, rows):
    """Public API reads a disposable copy: PersistentClient may write on open."""
    with tempfile.TemporaryDirectory(prefix="corpus-chroma-") as tmp:
        copy = Path(tmp) / "chroma"
        shutil.copytree(Path(source) / "chroma", copy)
        # Separate process closes native Windows handles before TemporaryDirectory cleanup.
        request = Path(tmp) / "request.json"
        request.write_text(canonical(dict(path=str(copy), identity=identity, meetings=meetings, rows=rows)), encoding="utf-8")
        import sys
        process = subprocess.run([sys.executable, "-B", "-m", "scripts.prepare_eval_corpus", "--verify-copy", str(request)],
                                 capture_output=True, text=True, encoding="utf-8")
        if process.returncode:
            raise CorpusError("Chroma public API verification failed: " + process.stderr.strip())
        return json.loads(process.stdout)


def verify_copy(request):
    import chromadb
    from chromadb.config import Settings
    client = chromadb.PersistentClient(path=request["path"], settings=Settings(anonymized_telemetry=False))
    name = "meetings-" + hashlib.sha256(request["identity"].encode()).hexdigest()[:16]
    collection = client.get_collection(name=name, embedding_function=None)
    return validate_collection(collection, request["meetings"], request["rows"])


def model_provenance(cache):
    repo = Path(cache) / "models--Xenova--bge-small-zh-v1.5"
    records = []
    for snapshot in sorted((repo / "snapshots").glob("*")):
        files = {}
        for name in ("onnx/model_quantized.onnx", "tokenizer.json"):
            p = snapshot / name
            if p.is_file():
                files[name] = dict(sha256=file_hash(p), bytes=p.stat().st_size)
        if files:
            records.append(dict(revision=snapshot.name, files=files))
    return dict(local_cached_snapshots=records,
                index_build_revision="unknown: not recorded at ingestion; cached revision is not proof of build revision",
                missing=["historical model/tokenizer file hashes at index build time"],
                cache_only=True, downloads_performed=False)


def code_provenance(root):
    paths = ["meeting_rag/corpus.py", "scripts/prepare_eval_corpus.py", "meeting_rag/chunks.py",
             "meeting_rag/vectors.py", "meeting_rag/service.py", "scripts/demo_stage_one.py", "scripts/verify_real_rag.py"]
    files = {p: file_hash(root / p) for p in paths}
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = None
    return dict(git_commit=commit, files=files, code_fingerprint=fingerprint(files),
                note="file hashes identify working code, including uncommitted changes")


def chunking_provenance(root, meeting_id, rows):
    if meeting_id == "real-arbitration-excerpt":
        report = root / "docs/real_transcript_demo.json"
        script = root / "scripts/verify_real_rag.py"
        max_chars = 300
    else:
        report = root / "docs/stage_one_llm_demo.json"
        script = root / "scripts/demo_stage_one.py"
        max_chars = 500
    matched = False
    if report.is_file():
        data = json.loads(report.read_text(encoding="utf-8"))
        candidates = data.get("chunks", []) + data.get("response", {}).get("sources", [])
        matched = any(c.get("meeting_id") == meeting_id and c.get("source_version") == rows[0]["source_version"] for c in candidates)
    return dict(builder_version="segment-builder-v1", builder_version_basis="current builder code",
                reported_parameters=dict(max_chars=max_chars, max_pause_seconds=3),
                parameter_basis=str(script.relative_to(root)), historical_config_persisted_in_sqlite=False,
                report_source_version_match=matched,
                missing=["authoritative ingestion configuration stored with source database"],
                note="parameters come from existing scripts, not a persisted ingestion receipt; not inferred from chunk length")


def export_corpus(sources, out, root, cache, verifier=verify_vectors):
    root, out = Path(root).resolve(), Path(out).resolve()
    sources = [Path(p).resolve() for p in sources]
    if len(sources) != 2 or {p.name for p in sources} != set(EXPECTED):
        raise CorpusError("formal stage_two_v1 requires exactly .rag-data and .rag-real; .rag-demo is excluded")
    for p in sources:
        if p != root / p.name:
            raise CorpusError(f"unexpected source path: {p}")
        if out == p or p in out.parents or out in p.parents:
            raise CorpusError("output must not overlap source directories")
    protected = [root / "docs/stage_one_llm_initial.json", root / "tests/rag/fixtures/first_citation_mismatch.json"]
    before = {p.name: tree_hashes(p) for p in sources}
    frozen_before = {p.relative_to(root).as_posix(): file_hash(p) for p in protected}
    groups, source_records, meeting_records, vector_configs, identities = [], [], [], [], set()
    try:
        for source in sorted(sources):
            identity, meetings, rows = read_source(source)
            identities.add(identity)
            counts = dict(Counter(r["meeting_id"] for r in rows))
            if counts != EXPECTED[source.name]:
                raise CorpusError(f"count/meeting mismatch for {source.name}: expected={EXPECTED[source.name]}, actual={counts}")
            vector_config = verifier(source, identity, meetings, rows)
            vector_configs.append(dict(source=source.name, **vector_config))
            groups.append(rows)
            source_records.append(dict(directory=source.name, meeting_ids=sorted(counts), source_files_sha256=before[source.name]))
            for meeting in meetings:
                selected = [r for r in rows if r["meeting_id"] == meeting["meeting_id"]]
                meeting_records.append(dict(meeting_id=meeting["meeting_id"], meeting_name=selected[0]["meeting_name"],
                    source_directory=source.name, ready_version=meeting["ready_version"], source_version=selected[0]["source_version"],
                    chunk_count=len(selected), content_fingerprint=fingerprint([{k:r[k] for k in FIELDS} for r in selected]),
                    chunking=chunking_provenance(root, meeting["meeting_id"], selected)))
        chunks = merge_chunks(groups)
        if len(chunks) != 9:
            raise CorpusError(f"expected 9 distinct chunks, got {len(chunks)}")
        expected_identity = "Xenova/bge-small-zh-v1.5/onnx/model_quantized.onnx-cls-v1"
        if identities != {expected_identity}:
            raise CorpusError(f"unexpected embedding identities: {sorted(identities)}")
    finally:
        after = {p.name: tree_hashes(p) for p in sources}
        frozen_after = {p.relative_to(root).as_posix(): file_hash(p) for p in protected}
        if before != after or frozen_before != frozen_after:
            raise CorpusError("source or frozen stage-one files changed during export; no snapshot published")
    provenance = model_provenance(cache)
    adapter_config = dict(pooling="CLS", normalize="L2", max_tokens=512, provider="CPUExecutionProvider", query_instruction=None)
    payload = dict(schema_version=1, corpus_version="stage_two_v1", chunks=chunks,
                   meeting_versions=[dict(meeting_id=m["meeting_id"], source_version=m["source_version"], ready_version=m["ready_version"])
                                     for m in sorted(meeting_records, key=lambda m:m["meeting_id"])],
                   embedding_identity=expected_identity, local_model_provenance=provenance,
                   adapter_configuration=adapter_config, vector_configurations=vector_configs)
    manifest = dict(schema_version=1, corpus_version="stage_two_v1", corpus_fingerprint=fingerprint(payload),
        fingerprint_definition="SHA256 canonical JSON of schema_version, corpus_version, full exported chunk rows (including existing source timestamps), meeting versions, embedding identity, local model provenance, adapter and vector configurations; no generation time or absolute paths",
        sources=source_records, meetings=sorted(meeting_records, key=lambda m:m["meeting_id"]),
        chunk_count=len(chunks), source_type_counts=dict(sorted(Counter(r["source_type"] for r in chunks).items())),
        embedding=dict(identity=expected_identity, provenance=provenance,
            current_adapter_configuration=adapter_config,
            actual_collection_configurations=vector_configs,
            limitation="current adapter settings are code evidence, not historical runtime attestation"),
        code=code_provenance(root), protected_files_sha256=frozen_before,
        validation=dict(sqlite_chroma_public_api="passed on temporary copies", source_files_unchanged=True,
                        frozen_stage_one_unchanged=True, expected_meetings=3, expected_chunks=9),
        limitations=["Two minutes documents have similar topics; independent meeting provenance is unverified.",
                      "Only one real 60-second transcript excerpt; one speaker is Unknown; speaker identities are not human verified.",
                      "Minutes speaker/time fields are null; confidence and original segment IDs were never stored in chunk rows.",
                      "No labels or retrieval metrics are included. Historical embedding revision and ingestion configuration are incompletely recorded." ])
    content = "".join(canonical(row) + "\n" for row in chunks)
    manifest["chunks_jsonl_sha256"] = hashlib.sha256(content.encode()).hexdigest()
    files = {"chunks.jsonl": content, "manifest.json": json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"}
    if out.is_dir() and not any(out.iterdir()):
        out.rmdir()
    if out.exists():
        for name, text in files.items():
            if not (out/name).is_file() or (out/name).read_bytes() != text.encode("utf-8"):
                raise CorpusError(f"existing snapshot differs: {out/name}; refuse overwrite")
        return manifest
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".freeze-") as tmp:
        staging = Path(tmp)/"snapshot"
        staging.mkdir()
        for name, text in files.items():
            (staging/name).write_bytes(text.encode("utf-8"))
        staging.rename(out)
    return manifest
