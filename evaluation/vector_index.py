"""Independent, deterministic vector index for the frozen evaluation corpus."""

import hashlib
import json
from pathlib import Path

import numpy as np

from meeting_rag.vectors import OnnxBGEEmbedding


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class FrozenVectorIndex:
    def __init__(self, chunks, *, model=None, index_dir=None):
        self.chunks = list(chunks)
        self.by_id = {chunk["chunk_id"]: chunk for chunk in self.chunks}
        if len(self.by_id) != len(self.chunks):
            raise ValueError("duplicate chunk_id in frozen corpus")
        self.embedding = model or OnnxBGEEmbedding(local_files_only=True)
        self.index_dir = Path(index_dir) if index_dir else None
        self.vectors = None
        self.model_files = {
            "model": self.embedding.model_path,
            "tokenizer": self.embedding.tokenizer_path,
        }

    def _file_hashes(self):
        return {
            name: {"sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                   "bytes": Path(path).stat().st_size}
            for name, path in self.model_files.items()
        }

    def build(self):
        self.vectors = np.asarray(self.embedding([c["content"] for c in self.chunks]), dtype=np.float32)
        if self.vectors.ndim != 2 or self.vectors.shape != (len(self.chunks), 512):
            raise ValueError(f"expected {len(self.chunks)}x512 embeddings, got {self.vectors.shape}")
        norms = np.linalg.norm(self.vectors, axis=1)
        if not np.allclose(norms, 1.0, atol=1e-5):
            raise ValueError("embedding adapter did not produce L2-normalized vectors")
        config = {
            "embedding_identity": self.embedding.identity,
            "revision": "75c43b069aac4d136ba6bc1122f995fedcfd2781",
            "files": self._file_hashes(),
            "pooling": "CLS", "normalization": "L2", "dimension": 512,
            "distance": "cosine", "query_instruction": None,
            "ranking": ["cosine_distance_ascending", "chunk_id_ascending"],
            "chunk_ids": [c["chunk_id"] for c in self.chunks],
            "chunk_content_sha256": [hashlib.sha256(c["content"].encode("utf-8")).hexdigest() for c in self.chunks],
        }
        self.config = config
        self.index_fingerprint = hashlib.sha256(_canonical(config).encode("utf-8")).hexdigest()
        if self.index_dir:
            self.index_dir.mkdir(parents=True, exist_ok=True)
            np.save(self.index_dir / "vectors.npy", self.vectors, allow_pickle=False)
            (self.index_dir / "index.json").write_text(_canonical({
                "index_fingerprint": self.index_fingerprint,
                "config": config,
                "chunk_count": len(self.chunks),
            }) + "\n", encoding="utf-8")
        return self

    def search(self, query, *, meeting_id=None, top_k=5):
        if self.vectors is None:
            raise RuntimeError("index has not been built")
        if top_k < 1:
            raise ValueError("top_k must be positive")
        candidates = [(i, c) for i, c in enumerate(self.chunks)
                      if meeting_id is None or c["meeting_id"] == meeting_id]
        query_vector = np.asarray(self.embedding([query])[0], dtype=np.float32)
        distances = 1.0 - np.asarray([float(np.dot(query_vector, self.vectors[i])) for i, _ in candidates])
        ranked = sorted(zip(candidates, distances), key=lambda item: (float(item[1]), item[0][1]["chunk_id"]))
        return [{"chunk_id": item[0][1]["chunk_id"], "meeting_id": item[0][1]["meeting_id"],
                 "distance": float(item[1])} for item in ranked[:top_k]]
