"""Aggregate statistics for the analytics view."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from taphook.db import RequestSummary

BUCKETS = 30
_NICE_WIDTHS = (1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600, 7200, 21600, 43200, 86400)
_LATENCY_BANDS: tuple[tuple[str, float], ...] = (
    ("under 10 ms", 10), ("10 to 50 ms", 50), ("50 to 100 ms", 100),
    ("100 to 500 ms", 500), ("0.5 to 1 s", 1000), ("over 1 s", math.inf),
)


def percentile(values: Sequence[float], fraction: float) -> float | None:
    """Nearest-rank percentile, or ``None`` for no data."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _epoch(item: RequestSummary) -> float:
    return datetime.fromisoformat(item.timestamp).timestamp()


def _bucket_width(span: float) -> int:
    needed = span / (BUCKETS - 1)
    return next((w for w in _NICE_WIDTHS if w >= needed), math.ceil(needed / 86400) * 86400)


def compute_stats(items: Sequence[RequestSummary], window: int | None,
                  now: float) -> dict[str, Any]:
    """Summarise ``items`` from the last ``window`` seconds (``None`` means all).

    A request "failed" when its caller received a status of 400 or above.
    Latency only covers requests that got a response from an upstream, because
    capture-only timings say nothing about your application.
    """
    if window is None:
        oldest = min((_epoch(item) for item in items), default=now)
        # Show at least five minutes so fresh data is not split into slivers.
        width = _bucket_width(max(now - oldest, 300))
    else:
        width = max(1, window // BUCKETS)
    # Aligned boundaries keep bars stable between polls.
    end = (math.floor(now / width) + 1) * width
    start = end - width * BUCKETS

    ok = [0] * BUCKETS
    failed = [0] * BUCKETS
    selected: list[RequestSummary] = []
    for item in items:
        moment = _epoch(item)
        if window is not None and moment < start:
            continue
        selected.append(item)
        index = min(BUCKETS - 1, max(0, int((moment - start) // width)))
        (failed if item.status >= 400 else ok)[index] += 1

    latencies = [i.duration_ms for i in selected if i.forward_status is not None]
    histogram = [0] * len(_LATENCY_BANDS)
    for value in latencies:
        histogram[next(n for n, (_, limit) in enumerate(_LATENCY_BANDS) if value < limit)] += 1

    by_path: dict[str, list[RequestSummary]] = {}
    for item in selected:
        by_path.setdefault(item.path, []).append(item)
    paths = sorted(by_path.items(), key=lambda pair: (-len(pair[1]), pair[0]))[:6]

    total = len(selected)
    failures = sum(failed)
    classes = Counter(f"{item.status // 100}xx" for item in selected)
    return {
        "total": total,
        "failed": failures,
        "success_rate": None if not total else round(100 * (total - failures) / total, 1),
        "replays": sum(item.is_replay for item in selected),
        "bytes": sum(item.size for item in selected),
        "latency": {
            "count": len(latencies),
            "p50": percentile(latencies, 0.5),
            "p95": percentile(latencies, 0.95),
            "max": max(latencies, default=None),
        },
        "bucket_seconds": width,
        "buckets": [
            {
                "start": datetime.fromtimestamp(start + n * width, timezone.utc).isoformat(),
                "ok": ok[n],
                "failed": failed[n],
            }
            for n in range(BUCKETS)
        ],
        "status_classes": [[name, classes[name]] for name in ("1xx", "2xx", "3xx", "4xx", "5xx")
                           if name != "1xx" or classes[name]],
        "methods": sorted(Counter(i.method for i in selected).items(),
                          key=lambda pair: (-pair[1], pair[0]))[:8],
        "latency_bands": [[label, histogram[n]] for n, (label, _) in enumerate(_LATENCY_BANDS)],
        "paths": [
            {
                "path": path,
                "count": len(group),
                "failed": sum(i.status >= 400 for i in group),
                "p50": percentile(
                    [i.duration_ms for i in group if i.forward_status is not None], 0.5),
            }
            for path, group in paths
        ],
    }
