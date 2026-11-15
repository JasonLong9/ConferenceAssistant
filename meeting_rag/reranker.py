"""Local ONNX cross-encoder for offline experiments; never downloads a model."""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

from .corpus import file_hash, fingerprint


INPUT_VERSION = "reranker-document-v1"


def document_text(chunk, mode="content"):
    """Serialize evidence only. IDs, ranks, labels and review notes are excluded."""
    if mode == "content":
        return chunk["content"]
    if mode != "metadata":
        raise ValueError("input mode must be content or metadata")
    fields = ("meeting_name", "source_type", "speaker_id", "start_time", "end_time")
    header = "\n".join(f"{key}: {chunk[key]}" for key in fields if chunk.get(key) is not None)
    return header + "\ncontent:\n" + chunk["content"]


class OnnxReranker:
    """BGE-style one-logit pair classifier, CPU only, local tokenizer.json + ONNX."""

    def __init__(self, model_dir, *, max_length=512, batch_size=4, threads=2):
        if max_length < 8 or batch_size < 1 or threads < 1:
            raise ValueError("invalid tokenizer/batch/thread configuration")
        directory = Path(model_dir).resolve()
        required = [directory / "onnx/model.onnx", directory / "tokenizer.json", directory / "config.json"]
        if any(not p.is_file() for p in required):
            raise FileNotFoundError("local reranker needs onnx/model.onnx, tokenizer.json and config.json; see docs/offline_reranker.md")
        # Hash before loading so model initialization excludes provenance I/O.
        files = {p.relative_to(directory).as_posix(): file_hash(p) for p in required}
        receipt = directory / "download_receipt.json"
        if receipt.is_file():
            files[receipt.name] = file_hash(receipt)
        config = json.loads(required[2].read_text(encoding="utf-8"))
        if config.get("num_labels", len(config.get("id2label", {"0": "score"}))) != 1:
            raise ValueError("reranker must have exactly one relevance logit")
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np, self.batch_size = np, batch_size
        started = time.perf_counter()
        self.tokenizer = Tokenizer.from_file(str(required[1]))
        self.tokenizer.enable_truncation(max_length=max_length, strategy="longest_first")
        self.tokenizer.enable_padding(pad_id=config.get("pad_token_id", 1), pad_token="<pad>")
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(required[0]), sess_options=options,
                                           providers=["CPUExecutionProvider"])
        self.load_ms = (time.perf_counter() - started) * 1000
        self.inputs = [x.name for x in self.session.get_inputs()]
        if not set(self.inputs).issubset({"input_ids", "attention_mask", "token_type_ids"}):
            raise ValueError("unsupported ONNX inputs")
        outputs = [x.name for x in self.session.get_outputs()]
        if "logits" not in outputs:
            raise ValueError("ONNX model must expose logits")
        self.provenance = {
            "backend": "onnxruntime", "backend_version": ort.__version__,
            "providers": self.session.get_providers(), "files_sha256": files,
            "max_length": max_length, "truncation": "longest_first",
            "batch_size": batch_size, "intra_op_threads": threads,
            "score": "raw_single_logit; higher_is_better; not_probability",
            "network_access": False,
        }
        self.provenance["fingerprint"] = fingerprint(self.provenance)

    def score_pairs(self, pairs):
        scores = []
        for offset in range(0, len(pairs), self.batch_size):
            encoded = self.tokenizer.encode_batch(pairs[offset:offset + self.batch_size])
            arrays = {"input_ids": [e.ids for e in encoded],
                      "attention_mask": [e.attention_mask for e in encoded],
                      "token_type_ids": [e.type_ids for e in encoded]}
            logits = self.session.run(["logits"], {
                name: self.np.asarray(arrays[name], dtype=self.np.int64) for name in self.inputs
            })[0]
            if logits.shape not in ((len(encoded),), (len(encoded), 1)):
                raise ValueError(f"expected one logit per pair, got {logits.shape}")
            scores.extend(float(x) for x in logits.reshape(-1))
        return scores


def rerank(question, candidates, scorer, *, mode="content"):
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be nonempty")
    ids = [c["chunk_id"] for c in candidates]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate reranker candidate")
    if not candidates:
        return []
    pairs = [(question, document_text(c, mode)) for c in candidates]
    scores = list(scorer.score_pairs(pairs))
    if len(scores) != len(candidates):
        raise ValueError("reranker returned the wrong score count")
    if any(isinstance(x, bool) or not math.isfinite(float(x)) for x in scores):
        raise ValueError("reranker scores must be finite numbers")
    rows = [dict(c, rrf_rank=c["rank"], reranker_score=float(s)) for c, s in zip(candidates, scores)]
    rows.sort(key=lambda r: (-r["reranker_score"], r["chunk_id"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return rows
