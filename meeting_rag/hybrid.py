"""Rank-only Reciprocal Rank Fusion for vector and BM25 candidates."""


def rrf_fuse(vector_results, bm25_results, chunks, *, rrf_k=60, meeting_id=None):
    if rrf_k <= 0:
        raise ValueError("rrf_k must be positive")
    # FrozenVectorIndex returns an ordered list without a rank field. Its
    # one-based position is the rank; omitting this lost the vector contribution.
    # Assign before filtering so explicit/global source ranks are preserved.
    vector_results = [dict(item, rank=item.get("rank", rank)) for rank, item in enumerate(vector_results, 1)]
    bm25_results = [dict(item, rank=item.get("rank", rank)) for rank, item in enumerate(bm25_results, 1)]
    for item in vector_results + bm25_results:
        rank = item["rank"]
        if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
            raise ValueError("candidate rank must be a positive integer")
    documents = {chunk["chunk_id"]: chunk for chunk in chunks}
    vector_by_id = {item["chunk_id"]: item for item in vector_results
                    if meeting_id is None or item.get("meeting_id") == meeting_id}
    bm25_by_id = {item["chunk_id"]: item for item in bm25_results
                  if meeting_id is None or item.get("meeting_id") == meeting_id}
    vector_candidates = [item for item in vector_results if meeting_id is None or item.get("meeting_id") == meeting_id]
    bm25_candidates = [item for item in bm25_results if meeting_id is None or item.get("meeting_id") == meeting_id]
    if len(vector_by_id) != len(vector_candidates) or len(bm25_by_id) != len(bm25_candidates):
        raise ValueError("duplicate candidate chunk_id")
    candidates = set(vector_by_id) | set(bm25_by_id)
    fused = []
    for chunk_id in candidates:
        if chunk_id not in documents:
            raise ValueError(f"candidate chunk_id not in frozen corpus: {chunk_id}")
        vector = vector_by_id.get(chunk_id)
        bm25 = bm25_by_id.get(chunk_id)
        vector_rank = vector.get("rank") if vector else None
        bm25_rank = bm25.get("rank") if bm25 else None
        score = ((1.0 / (rrf_k + vector_rank)) if vector_rank else 0.0) + \
                ((1.0 / (rrf_k + bm25_rank)) if bm25_rank else 0.0)
        document = documents[chunk_id]
        fused.append({
            "chunk_id": chunk_id, "meeting_id": document["meeting_id"],
            "content": document["content"], "source_type": document.get("source_type"),
            "speaker_id": document.get("speaker_id"), "start_time": document.get("start_time"),
            "end_time": document.get("end_time"), "vector_rank": vector_rank,
            "vector_distance": vector.get("distance") if vector else None,
            "bm25_rank": bm25_rank, "bm25_score": bm25.get("bm25_score") if bm25 else None,
            "rrf_score": score,
        })
    fused.sort(key=lambda item: (-item["rrf_score"], item["chunk_id"]))
    for rank, item in enumerate(fused, 1):
        item["rank"] = rank
    return fused
