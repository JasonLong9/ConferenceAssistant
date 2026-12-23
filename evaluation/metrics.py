"""Ranking metrics for frozen retrieval evaluations."""

import math
from collections import defaultdict


def ndcg_at_k(ranked_ids, relevant_ids, k, *, gains=None):
    """Return nDCG@K with binary relevance (or optional {chunk_id: gain} dict)."""
    ranked = list(ranked_ids[:k])
    relevant = set(relevant_ids)
    if not relevant or k <= 0:
        return None
    def gain(cid):
        if gains is not None:
            return float(gains.get(cid, 0.0))
        return 1.0 if cid in relevant else 0.0
    dcg = sum(gain(cid) / math.log2(idx + 2) for idx, cid in enumerate(ranked))
    ideal_gains = sorted((gain(cid) for cid in relevant), reverse=True)[:k]
    idcg = sum(g / math.log2(idx + 2) for idx, g in enumerate(ideal_gains))
    return (dcg / idcg) if idcg > 0 else 0.0


def ranking_metrics(ranked_ids, relevant_ids, k):
    """Return Hit@K, Recall@K, MRR@K and nDCG@K for one answerable question."""
    ranked = list(ranked_ids[:k])
    relevant = set(relevant_ids)
    hits = [index + 1 for index, chunk_id in enumerate(ranked) if chunk_id in relevant]
    return {
        "hit": 1 if hits else 0,
        "recall": (len(set(ranked) & relevant) / len(relevant)) if relevant else None,
        "mrr": (1.0 / hits[0]) if hits else 0.0,
        "ndcg": ndcg_at_k(ranked, relevant, k),
    }


def aggregate(rows, *, k):
    """Aggregate answerable rows, retaining explicit non-answerable counts."""
    answerable = [row for row in rows if row.get("expected_behavior") == "answer"]
    unanswerable = [row for row in rows if row.get("expected_behavior") == "refuse"]
    values = [ranking_metrics(row["ranked_ids"], row["relevant_chunk_ids"], k) for row in answerable]
    ndcg_vals = [v["ndcg"] for v in values if v["ndcg"] is not None]
    summary = {
        "k": k,
        "answerable_count": len(answerable),
        "unanswerable_count": len(unanswerable),
        "metric_count": len(values),
        "hit_at_k": (sum(v["hit"] for v in values) / len(values)) if values else None,
        "recall_at_k": (sum(v["recall"] for v in values) / len(values)) if values else None,
        "mrr_at_k": (sum(v["mrr"] for v in values) / len(values)) if values else None,
        "ndcg_at_k": (sum(ndcg_vals) / len(ndcg_vals)) if ndcg_vals else None,
    }
    by_category = defaultdict(list)
    for row, value in zip(answerable, values):
        by_category[row["category"]].append(value)
    summary["by_category"] = {
        category: {
            "answerable_count": len(items),
            "hit_at_k": sum(v["hit"] for v in items) / len(items),
            "recall_at_k": sum(v["recall"] for v in items) / len(items),
            "mrr_at_k": sum(v["mrr"] for v in items) / len(items),
            "ndcg_at_k": (sum(v["ndcg"] for v in items if v["ndcg"] is not None) /
                          max(1, sum(v["ndcg"] is not None for v in items))),
        }
        for category, items in sorted(by_category.items())
    }
    return summary
