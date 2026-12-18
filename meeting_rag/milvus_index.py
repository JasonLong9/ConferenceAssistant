"""Milvus implementation of the meeting snapshot vector index."""

import hashlib
import json


class MilvusIndex:
    def __init__(self, uri, embedding, *, namespace, token=None):
        from pymilvus import DataType, MilvusClient

        self.embedding = embedding
        self.identity = embedding.identity
        self.name = "conference_" + hashlib.sha256(
            f"{namespace}:{self.identity}".encode()
        ).hexdigest()[:24]
        self.client = MilvusClient(uri=uri, token=token or "", timeout=15)
        try:
            if not self.client.has_collection(self.name):
                dimension = len(embedding(["dimension probe"])[0])
                schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False)
                schema.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=64)
                schema.add_field("snapshot", DataType.VARCHAR, max_length=64)
                schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=dimension)
                indexes = self.client.prepare_index_params()
                indexes.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
                self.client.create_collection(self.name, schema=schema, index_params=indexes,
                                              consistency_level="Strong")
            self.client.load_collection(self.name)
        except Exception:
            self.client.close()
            raise

    def upsert(self, chunks, snapshot):
        for start in range(0, len(chunks), 64):
            batch = chunks[start:start + 64]
            vectors = self.embedding([chunk.content for chunk in batch])
            self.client.upsert(self.name, [
                {"chunk_id": chunk.chunk_id, "snapshot": snapshot, "embedding": vector}
                for chunk, vector in zip(batch, vectors)
            ], timeout=30)

    def verify(self, chunks, snapshot):
        for start in range(0, len(chunks), 64):
            ids = [chunk.chunk_id for chunk in chunks[start:start + 64]]
            rows = self.client.get(self.name, ids, output_fields=["chunk_id", "snapshot"],
                                   consistency_level="Strong", timeout=30)
            if {row["chunk_id"] for row in rows if row["snapshot"] == snapshot} != set(ids):
                raise RuntimeError("Milvus snapshot verification failed")
        if not self.search(chunks[0].content, [snapshot], 1):
            raise RuntimeError("Milvus snapshot query failed")

    def search(self, query, snapshots, top_k):
        if not snapshots or top_k <= 0:
            return []
        hits = self.client.search(
            self.name, data=self.embedding([query]), anns_field="embedding",
            filter="snapshot in " + json.dumps(snapshots), limit=top_k,
            output_fields=["chunk_id"],
            search_params={"metric_type": "COSINE"}, consistency_level="Strong", timeout=30,
        )
        return [(hit["entity"]["chunk_id"], 1.0 - float(hit["distance"])) for hit in hits[0]]

    def delete(self, ids):
        for start in range(0, len(ids), 64):
            self.client.delete(self.name, ids=ids[start:start + 64], timeout=30)

    def close(self):
        self.client.close()
