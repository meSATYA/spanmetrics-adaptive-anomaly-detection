# Adaptive anomaly detection for span metrics

This is a production-oriented blueprint and a small, dependency-free reference
engine for alerting on OpenTelemetry span metrics without static service
thresholds. The engine is in [span_anomaly_detector.py](span_anomaly_detector.py).

## What should be measured

Create time series at a fixed 5-minute resolution, keyed by:

`service.name × deployment.environment × operation/route-template × metric`

Never use raw URL paths, trace IDs, request IDs, user IDs, or arbitrary span
attributes as labels. They make baselines meaningless and can blow up metric
cardinality. Normalize routes, cap operation names, and route unmatched spans
to an `other` bucket.

Recommended signals:

| Signal | Aggregate | Why |
| --- | --- | --- |
| Latency | p50, p95, p99 duration | Separates broad slowdown from tail pain |
| Errors | failed spans / eligible spans | Catch reliability failures |
| Throughput | eligible spans / second | Detect drops and traffic shifts |
| Dependency latency/errors | same dimensions, with peer service | Find upstream causes |
| Saturation | queue age, pool utilization, CPU throttling | Explain cause; do not derive from spans alone |

For latency, prefer duration histograms and derive quantiles in the backend.
The detector consumes a periodic aggregate such as `p95_ms`. For ratio metrics,
also supply the interval denominator as `volume`.

## Detection strategy

1. **Seasonal robust baseline.** Compare a point with the matching
   weekday/15-minute slot. Median and MAD (median absolute deviation), not a
   plain mean and standard deviation, keep prior incidents from inflating the
   threshold. The band is `median ± 3.5 × 1.4826 × MAD`.
2. **Rolling fallback.** Until a time slot has eight historic observations,
   use a 7-day recent baseline. Before 24 observations the series is in
   learning mode: store data and emit no paging alert.
3. **Evidence-aware decisions.** Low-volume p95 and error-ratio points are
   learned but not paged. Error ratios add binomial sampling noise to the
   historical variation.
4. **Materiality and persistence.** A result must breach its prediction band
   *and* move by at least 50% from its expectation, for three eligible windows.
   Tune those policy values per metric class—not per service.
5. **Alert grouping and cause ranking.** Group child alerts by service and
   deployment change. Rank probable causes from dependency changes, error
   class, Kubernetes events, saturation, and recently deployed versions.

### Methods used by the adaptive detector

This implementation uses transparent statistical methods rather than an opaque
ML model. Each method solves a different static-threshold failure mode.

| Method | Implementation | Problem it addresses |
| --- | --- | --- |
| Seasonal segmentation | Separate baseline for each UTC weekday/15-minute slot | Monday morning is not judged against Sunday night |
| Robust location | Historical median | Prior outages do not pull the expectation upward like a mean can |
| Robust scale | MAD × 1.4826 | Outliers do not inflate the anomaly band |
| Prediction interval | `median ± sensitivity × robust_sigma` | Creates per-series adaptive bounds |
| Rolling fallback | Recent 7-day robust history | Detects before a time-of-week bucket is populated |
| Cold-start suppression | Minimum 24 observations | Stops first-day noise from paging |
| Evidence gate | Minimum span volume and binomial error-ratio noise | Avoids conclusions from tiny samples |
| Materiality gate | Minimum relative departure from expectation | Filters trivial changes |
| Persistence gate | Three eligible breached intervals | Prevents transient alert flapping |

The default sensitivity is 3.5 robust standard deviations—conservative for
real observability distributions. Flat series receive a 2% noise floor so
minor collection or rounding differences cannot produce false alerts.

### Detection lifecycle

```mermaid
flowchart LR
  A["5-minute span aggregate"] --> B{"Enough history?"}
  B -- No --> C["Learn only"]
  B -- Yes --> D{"Seasonal bucket ready?"}
  D -- Yes --> E["Median/MAD seasonal baseline"]
  D -- No --> F["Rolling robust baseline"]
  E --> G{"Enough span volume?"}
  F --> G
  G -- No --> C
  G -- Yes --> H{"Outside band and material?"}
  H -- No --> I["Clear breach streak"]
  H -- Yes --> J{"3 consecutive intervals?"}
  J -- No --> K["Increment streak"]
  J -- Yes --> L["Emit explainable anomaly"]
```

An anomaly carries its observed value, expected value, prediction bounds,
robust score, severity, and whether a seasonal or rolling baseline was used.
The LGTM dashboard visualizes those values; Grafana alerts on the mature breach
signal rather than recreating a hidden threshold in PromQL.

### Deliberately outside the current detector

The reference is univariate per metric series. It does not yet perform
change-point detection, holiday calendars, forecasting, or causal inference.
Add those after shadow-mode evaluation proves a need. Use a change-point model
for sustained legitimate shifts; correlate deployments, dependencies, and
saturation to rank causes; use an LLM for incident summaries and evidence
retrieval—not as the sole authority for paging.

The reference code uses an in-memory baseline for clarity. Persist it in a
time-series store, Redis, or a compact feature store in production.

## Runnable LGTM + Grafana simulation

The [LGTM simulation](lgtm-simulation/README.md) provisions Grafana, Loki,
Tempo, Mimir, an OpenTelemetry Collector, a Prometheus bridge, an adaptive
metric simulator, a dashboard, and a Grafana-managed sustained-anomaly rule.
It is the quickest way to see the learned prediction interval and alert
lifecycle end to end.

![Grafana dashboard simulation](grafana_dashboard_simulation.png)

## Example

```python
from datetime import datetime, timezone
from span_anomaly_detector import AdaptiveSpanDetector, SpanMetric

detector = AdaptiveSpanDetector()
event = detector.evaluate(SpanMetric(
    service="checkout", operation="POST /orders", environment="prod",
    metric="p95_ms", timestamp=datetime.now(timezone.utc), value=740,
    volume=1_240,
))
if event:
    print(event.severity, event.reason, event.lower, event.upper)
```

## Production architecture

```mermaid
flowchart LR
  A["Instrumented services"] --> B["OpenTelemetry Collector"]
  B --> C["Span metrics processor"]
  C --> D["Metric store: histograms, counters"]
  D --> E["Feature / baseline worker"]
  E --> F["Adaptive detection service"]
  F --> G["Alert grouping + incident system"]
  H["Deployments, logs, K8s events, SLOs"] --> F
  F --> I["Operator feedback: valid / expected / false positive"]
  I --> E
```

Keep detector state keyed by the same low-cardinality series identity. Use a
stream processor for 5-minute evaluation and a nightly job to recalibrate
minimum-volume and persistence policies from labeled outcomes. Keep raw
histograms for 30–90 days; keep compact baseline features for at least 13
weeks so the model can learn longer business cycles.

## Alert policy that operators can trust

An anomaly is not automatically a page. Route it through these gates:

- **Page:** anomaly persists, affects a critical operation, and coincides with
  SLO burn, elevated errors, or correlated dependency/saturation evidence.
- **Ticket / Slack:** sustained performance anomaly with no user-impact signal.
- **Record only:** cold start, deploy canary, maintenance window, very low
  traffic, or a newly appearing operation.

Every alert should include the observed value, expected value, interval,
sample count, breach score, baseline source, related deployment, and top
correlated service/dependency. This makes the alert auditable rather than a
black box.

## Edge cases and safeguards

- **Cold starts / new routes:** learning-only until enough data exists; inherit
  a loose service+metric prior only for dashboards, never paging.
- **Growth or traffic migration:** separately detect throughput shifts; reset or
  downweight the baseline after a sustained level change, otherwise normal new
  traffic looks anomalous forever.
- **Incidents poisoning history:** score before learning and quarantine points
  during confirmed incidents. Do not train on maintenance windows.
- **Deploys:** annotate but do not blanket-suppress. A deploy-correlated anomaly
  should be easier to investigate, not invisible.
- **Sparse / bursty workloads:** aggregate into 15–60 minute windows or use a
  count model; percentiles with five spans are not a reliable signal.
- **Flat baselines:** impose a small relative noise floor (2% here) so tiny
  rounding differences do not trigger alerts.
- **Missing telemetry:** make a distinct data-quality alert; never interpret a
  missing series as healthy.
- **Clock / backfill data:** process by event time with a watermark; do not
  silently revise pages from late samples.
- **High cardinality:** enforce label allowlists and top-K operation tracking.

## Next implementation milestones

1. Configure OpenTelemetry span-to-metrics aggregation and route
   normalization; establish data quality dashboards.
2. Run detection in shadow mode for 2–4 weeks. Capture operator verdicts and
   measure precision, recall against incidents, lead time, and alert volume.
3. Tune policy by signal class, add SLO burn correlation, and enable ticketing
   before paging.
4. Add change-point detection and multivariate cause ranking after the
   univariate system is trustworthy. ML should improve triage, not hide simple
   behavior behind an opaque model.
