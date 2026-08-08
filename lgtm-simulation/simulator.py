"""Exports realistic span-metric aggregates and adaptive bounds for Grafana."""
import os, random, time
from datetime import datetime, timedelta, timezone
from prometheus_client import Gauge, start_http_server
from span_anomaly_detector import AdaptiveSpanDetector, SpanMetric

INTERVAL = float(os.getenv("INTERVAL_SECONDS", "5"))
INCIDENT_START = int(os.getenv("INCIDENT_START_TICK", "55"))
INCIDENT_LENGTH = int(os.getenv("INCIDENT_LENGTH_TICKS", "18"))
LABELS = ["service", "operation", "environment", "metric"]
value_gauge = Gauge("span_metric_value", "Observed interval span metric", LABELS)
expected_gauge = Gauge("span_metric_expected", "Adaptive expected metric value", LABELS)
upper_gauge = Gauge("span_metric_upper_bound", "Adaptive upper prediction bound", LABELS)
lower_gauge = Gauge("span_metric_lower_bound", "Adaptive lower prediction bound", LABELS)
score_gauge = Gauge("span_metric_anomaly_score", "Robust deviation score", LABELS)
breach_gauge = Gauge("span_metric_breach", "Matured adaptive anomaly breach (0 or 1)", LABELS)
volume_gauge = Gauge("span_metric_volume", "Number of spans in the interval", LABELS)

def labels(metric): return metric.service, metric.operation, metric.environment, metric.metric

def publish_bounds(detector, point, event):
    baseline = detector._baseline(point)  # exported solely to explain the decision
    lab = labels(point)
    value_gauge.labels(*lab).set(point.value)
    volume_gauge.labels(*lab).set(point.volume)
    breach_gauge.labels(*lab).set(1 if event else 0)
    if baseline:
        expected, sigma, _ = baseline
        expected_gauge.labels(*lab).set(expected)
        lower_gauge.labels(*lab).set(max(0, expected - detector.sensitivity * sigma))
        upper_gauge.labels(*lab).set(expected + detector.sensitivity * sigma)
        score_gauge.labels(*lab).set(abs(point.value - expected) / sigma)

def main():
    start_http_server(8000)
    detector = AdaptiveSpanDetector(min_history_samples=24, min_bucket_samples=99, persistence=3, allowed_change=0.25, min_volume=30)
    now = datetime.now(timezone.utc) - timedelta(minutes=5 * 36)
    for _ in range(36):
        detector.evaluate(SpanMetric("checkout", "POST /orders", "prod", "p95_ms", now, 120 + random.uniform(-6, 6), 500))
        now += timedelta(minutes=5)
    tick = 0
    while True:
        incident = INCIDENT_START <= tick < INCIDENT_START + INCIDENT_LENGTH
        for service, operation, normal, added, volume in [
            ("checkout", "POST /orders", 120, 210, 500),
            ("payment", "POST /charge", 90, 160, 400),
        ]:
            point = SpanMetric(service, operation, "prod", "p95_ms", now, normal + random.uniform(-8, 8) + (added if incident else 0), volume)
            publish_bounds(detector, point, detector.evaluate(point))
        now += timedelta(minutes=5); tick += 1; time.sleep(INTERVAL)

if __name__ == "__main__": main()
