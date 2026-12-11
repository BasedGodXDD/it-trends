from __future__ import annotations

import math
from typing import Any


SOURCE_WEIGHTS = {"github": 0.35, "hackernews": 0.35, "stackoverflow": 0.30}


def growth_percent(recent: int, previous: int) -> float:
    if recent == 0 and previous == 0:
        return 0.0
    raw = ((recent - previous) / max(previous, 1)) * 100
    return round(max(-100.0, min(300.0, raw)), 1)


def score_observations(
    observations: dict[str, dict[str, dict[str, int]]],
    source_status: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    source_max = {
        source: max(
            (counts.get(source, {}).get("recent", 0) for counts in observations.values()),
            default=0,
        )
        for source in SOURCE_WEIGHTS
    }
    results: list[dict[str, Any]] = []

    for topic_id, by_source in observations.items():
        recent_total = sum(values.get("recent", 0) for values in by_source.values())
        previous_total = sum(values.get("previous", 0) for values in by_source.values())
        if recent_total == 0:
            continue

        used_sources = [
            source for source, values in by_source.items()
            if values.get("recent", 0) or values.get("previous", 0)
        ]
        weighted_growth = 0.0
        weight_total = 0.0
        activity = 0.0
        activity_weight = 0.0

        for source, weight in SOURCE_WEIGHTS.items():
            values = by_source.get(source, {})
            recent = int(values.get("recent", 0))
            previous = int(values.get("previous", 0))
            if recent or previous:
                weighted_growth += growth_percent(recent, previous) * weight
                weight_total += weight
            maximum = source_max[source]
            if maximum:
                activity += (math.log1p(recent) / math.log1p(maximum)) * weight
                activity_weight += weight

        momentum = round(weighted_growth / weight_total, 1) if weight_total else 0.0
        normalized_activity = activity / activity_weight if activity_weight else 0.0
        growth_component = max(0.0, min(100.0, 50.0 + momentum / 6.0))
        source_coverage = 0.8 + (0.2 * len(used_sources) / len(SOURCE_WEIGHTS))
        score = round((0.6 * normalized_activity * 100 + 0.4 * growth_component) * source_coverage)

        results.append({
            "id": topic_id,
            "recent_total": recent_total,
            "previous_total": previous_total,
            "change_percent": momentum,
            "score": max(0, min(100, score)),
            "sources": {
                source: {
                    "recent": int(by_source.get(source, {}).get("recent", 0)),
                    "previous": int(by_source.get(source, {}).get("previous", 0)),
                    "change_percent": growth_percent(
                        int(by_source.get(source, {}).get("recent", 0)),
                        int(by_source.get(source, {}).get("previous", 0)),
                    ),
                    "status": source_status.get(source, {}).get("status", "unknown"),
                }
                for source in SOURCE_WEIGHTS
            },
        })

    return sorted(results, key=lambda item: (item["score"], item["recent_total"]), reverse=True)
