"""Adaptive, seasonality-aware anomaly detection for span metrics.

This module is dependency-free by design so it can run in a collector-side
processor, a batch job, or a streaming consumer. Feed it one aggregated point
per fixed interval for each service/operation/metric series.

It deliberately does *not* use a single global threshold. A threshold is a
prediction interval learned for the appropriate time-of-week bucket, with a
robust rolling fallback while the system is still learning.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from math import sqrt
from statistics import median
from typing import Deque, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class SpanMetric:
    """One interval aggregate (normally a 5-minute window).

    `value` is e.g. p95 latency in ms, error ratio in [0, 1], or request rate.
    `volume` is the number of contributing spans/requests and is used to avoid
    treating tiny samples as evidence for rate/percentile anomalies.
    """
    service: str
    operation: str
    environment: str
    metric: str
    timestamp: datetime
    value: float
    volume: int

    @property
    def key(self) -> Tuple[str, str, str, str]:
        return self.service, self.operation, self.environment, self.metric


@dataclass(frozen=True)
class Anomaly:
    key: Tuple[str, str, str, str]
    timestamp: datetime
    value: float
    expected: float
    lower: float
    upper: float
    score: float
    severity: str
    reason: str


class AdaptiveSpanDetector:
    """Robust baseline model with hourly-weekly seasonality and guardrails.

    The detector uses a median/MAD prediction band so a past outage does not
    pull a normal average upward. Baselines are held in 15-minute slots for
    each weekday (672 buckets/week), while a recent global window provides a
    cold-start and sparse-operation fallback.

    Alerts need `persistence` anomalous *eligible* intervals. This reduces
    flapping without hiding a sustained regression. For error ratios, a
    Wilson-style uncertainty floor makes conclusions conservative at low QPS.
    """
    def __init__(
        self,
        history_size: int = 2016,  # 7 days @ 5 minutes
        min_bucket_samples: int = 8,
        min_history_samples: int = 24,
        min_volume: int = 30,
        sensitivity: float = 3.5,
        persistence: int = 3,
        allowed_change: float = 0.50,
    ) -> None:
        self.history_size = history_size
        self.min_bucket_samples = min_bucket_samples
        self.min_history_samples = min_history_samples
        self.min_volume = min_volume
        self.sensitivity = sensitivity
        self.persistence = persistence
        self.allowed_change = allowed_change
        self._history: Dict[Tuple[str, str, str, str], Deque[float]] = defaultdict(
            lambda: deque(maxlen=history_size)
        )
        self._buckets: Dict[Tuple[Tuple[str, str, str, str], int], Deque[float]] = defaultdict(
            lambda: deque(maxlen=16)  # ~4 weeks per 15-min weekday slot
        )
        self._streaks: Dict[Tuple[str, str, str, str], int] = defaultdict(int)

    @staticmethod
    def _season_slot(ts: datetime) -> int:
        ts = ts.astimezone(timezone.utc)
        return ts.weekday() * 96 + ts.hour * 4 + ts.minute // 15

    @staticmethod
    def _median_mad(values: List[float]) -> Tuple[float, float]:
        centre = median(values)
        mad = median([abs(x - centre) for x in values])
        # MAD * 1.4826 estimates sigma under a normal distribution. Give an
        # exactly-flat series a small but useful envelope rather than zero.
        return centre, max(mad * 1.4826, max(abs(centre) * 0.02, 1e-9))

    def _baseline(self, point: SpanMetric) -> Optional[Tuple[float, float, str]]:
        history = list(self._history[point.key])
        if len(history) < self.min_history_samples:
            return None
        bucket = list(self._buckets[(point.key, self._season_slot(point.timestamp))])
        values = bucket if len(bucket) >= self.min_bucket_samples else history
        centre, sigma = self._median_mad(values)
        source = "seasonal" if values is bucket else "rolling"
        return centre, sigma, source

    def _is_eligible(self, point: SpanMetric) -> bool:
        # Low count p95s and rates are noisy. Keep learning, but do not page.
        if point.metric in {"error_ratio", "availability", "p95_ms", "p99_ms"}:
            return point.volume >= self.min_volume
        return True

    def evaluate(self, point: SpanMetric) -> Optional[Anomaly]:
        """Score a point, update its baseline, and return a matured alert."""
        if point.timestamp.tzinfo is None:
            raise ValueError("timestamp must include a timezone")
        baseline = self._baseline(point)
        result: Optional[Anomaly] = None
        eligible = self._is_eligible(point)

        if baseline and eligible:
            expected, sigma, source = baseline
            # Error ratios have sample-size uncertainty. A binomial standard
            # error is added to the robust historical noise floor.
            if point.metric == "error_ratio":
                sigma = sqrt(sigma * sigma + max(expected * (1 - expected), 0) / point.volume)
            lower = max(0.0, expected - self.sensitivity * sigma)
            upper = expected + self.sensitivity * sigma
            # Avoid alerting on statistically real but operationally trivial drift.
            material = abs(point.value - expected) >= max(abs(expected) * self.allowed_change, 1e-9)
            abnormal = point.value < lower or point.value > upper
            if abnormal and material:
                self._streaks[point.key] += 1
                if self._streaks[point.key] >= self.persistence:
                    score = abs(point.value - expected) / sigma
                    severity = "critical" if score >= self.sensitivity * 2 else "warning"
                    direction = "high" if point.value > upper else "low"
                    result = Anomaly(
                        point.key, point.timestamp, point.value, expected, lower, upper,
                        score, severity,
                        f"{source} baseline exceeded on {direction} side for "
                        f"{self._streaks[point.key]} consecutive eligible intervals",
                    )
            else:
                self._streaks[point.key] = 0

        # Learn after scoring so today's incident cannot justify itself. In a
        # production pipeline, exclude confirmed incidents from this update too.
        self._history[point.key].append(point.value)
        self._buckets[(point.key, self._season_slot(point.timestamp))].append(point.value)
        return result

