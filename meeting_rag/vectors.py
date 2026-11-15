"""Chroma public API only. Embedding configuration is part of collection identity."""

import hashlib
import math
import re


class HashEmbedding:
    """Offline lexical vector smoke baseline; NOT a semantic embedding model."""

    identity = "char-ngram-sha256-512-v1"

    def __call__(self, texts):
        vectors = []
        for text in texts:
            text = re.sub(r"\s+", "", text.lower())
            vector = [0.0] * 512
            for n in (1, 2, 3):
                for i in range(len(text) - n + 1):
                    key = hashlib.sha256(text[i:i + n].encode()).digest()
                    vector[int.from_bytes(key[:4], "big") % 512] += 1 if key[4] % 2 else -1
            norm = math.sqrt(sum(x * x for x in vector)) or 1
            vectors.append([x / norm for x in vector])
        return vectors


class BGEEmbedding:
    identity = "BAAI/bge-small-zh-v1.5"

    def __init__(self, model=identity):
        from sentence_transformers import SentenceTransformer
        self.identity = model
        self.model = SentenceTransformer(model)

    def __call__(self, texts):
        return self.model.encode(texts, normalize_embeddings=True).tolist()


class OnnxBGEEmbedding:
    """CPU quantized conversion of BGE; CLS pooling and L2 normalization."""

    identity = "Xenova/bge-small-zh-v1.5/onnx/model_quantized.onnx-cls-v1"

    def __init__(self, *, local_files_only=False):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer
        repo = "Xenova/bge-small-zh-v1.5"
        download_options = {"local_files_only": True} if local_files_only else {}
        model = hf_hub_download(repo, "onnx/model_quantized.onnx", **download_options)
        tokenizer = hf_hub_download(repo, "tokenizer.json", **download_options)
        self.model_path = model
        self.tokenizer_path = tokenizer
        self.local_files_only = local_files_only
        self.tokenizer = Tokenizer.from_file(tokenizer)
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        self.session = ort.InferenceSession(model, providers=["CPUExecutionProvider"])

    def __call__(self, texts):
        import numpy as np
        encoded = self.tokenizer.encode_batch(texts)
        inputs = dict(input_ids=np.array([e.ids for e in encoded], dtype=np.int64),
                      attention_mask=np.array([e.attention_mask for e in encoded], dtype=np.int64),
                      token_type_ids=np.array([e.type_ids for e in encoded], dtype=np.int64))
        output = self.session.run(None, {i.name: inputs[i.name] for i in self.session.get_inputs()})[0]
        vectors = output[:, 0, :] if output.ndim == 3 else output
        return (vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)).tolist()


class ChromaIndex:
    def __init__(self, path, embedding):
        import chromadb
        self.embedding = embedding
        self.identity = embedding.identity
        client = chromadb.PersistentClient(path=str(path))
        name = "meetings-" + hashlib.sha256(self.identity.encode()).hexdigest()[:16]
        self.collection = client.get_or_create_collection(
            name=name, metadata={"hnsw:space": "cosine"}, embedding_function=None)

    def upsert(self, chunks, snapshot):
        for start in range(0, len(chunks), 64):
            batch = chunks[start:start + 64]
            self.collection.upsert(
                ids=[c.chunk_id for c in batch], documents=[c.content for c in batch],
                embeddings=self.embedding([c.content for c in batch]),
                metadatas=[dict(c.metadata(), snapshot=snapshot) for c in batch])

    def verify(self, chunks, snapshot):
        stored = self.collection.get(where={"snapshot": snapshot}, include=[])
        if set(stored["ids"]) != {c.chunk_id for c in chunks}:
            raise RuntimeError("vector ID verification failed")
        result = self.collection.query(query_embeddings=self.embedding([chunks[0].content]),
                                       n_results=1, where={"snapshot": snapshot}, include=[])
        if not result["ids"][0]:
            raise RuntimeError("vector query verification failed")

    def search(self, query, snapshots, top_k):
        result = self.collection.query(query_embeddings=self.embedding([query]),
                                       n_results=top_k,
                                       where={"snapshot": {"$in": snapshots}},
                                       include=["distances"])
        return list(zip(result["ids"][0], result["distances"][0]))

    def delete(self, ids):
        for start in range(0, len(ids), 64):
            self.collection.delete(ids=ids[start:start + 64])
