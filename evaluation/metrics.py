"""Ranking metrics for frozen retrieval evaluations."""

from collections import defaultdict


def ranking_metrics(ranked_ids, relevant_ids, k):
    """Return Hit@K, Recall@K and MRR@K for one answerable question."""
    ranked = list(ranked_ids[:k])
    relevant = set(relevant_ids)
    hits = [index + 1 for index, chunk_id in enumerate(ranked) if chunk_id in relevant]
    return {
        "hit": 1 if hits else 0,
        "recall": (len(set(ranked) & relevant) / len(relevant)) if relevant else None,
        "mrr": (1.0 / hits[0]) if hits else 0.0,
    }


def aggregate(rows, *, k):
    """Aggregate answerable rows, retaining explicit non-answerable counts."""
    answerable = [row for row in rows if row.get("expected_behavior") == "answer"]
    unanswerable = [row for row in rows if row.get("expected_behavior") == "refuse"]
    values = [ranking_metrics(row["ranked_ids"], row["relevant_chunk_ids"], k) for row in answerable]
    summary = {
        "k": k,
        "answerable_count": len(answerable),
        "unanswerable_count": len(unanswerable),
        "metric_count": len(values),
        "hit_at_k": (sum(v["hit"] for v in values) / len(values)) if values else None,
        "recall_at_k": (sum(v["recall"] for v in values) / len(values)) if values else None,
        "mrr_at_k": (sum(v["mrr"] for v in values) / len(values)) if values else None,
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
        }
        for category, items in sorted(by_category.items())
    }
    return summary
