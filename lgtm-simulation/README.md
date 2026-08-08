# LGTM adaptive-anomaly simulation

This compose stack turns the adaptive detector into an observable demo:

```text
synthetic span-metric intervals -> adaptive detector -> Prometheus scrape
                                             -> Mimir -> Grafana dashboard + alert rule
real application spans -> OTel Collector -> Tempo + spanmetrics -> Mimir
application logs ----------------------------------------------> Loki (add a log exporter)
```

It runs **Loki, Grafana, Tempo, Mimir**, Prometheus as the lightweight scrape
and remote-write bridge, and an OpenTelemetry Collector. The included simulator
creates a normal p95-latency baseline, then injects a correlated checkout and
payment latency incident after roughly five minutes. Each five-second wall-clock
cycle represents one 5-minute metric interval.

## Start it

From this folder:

```powershell
docker compose up --build
```

Open [Grafana](http://localhost:3000) and sign in as `admin` / `admin`.
The provisioned **Observability / Adaptive Span Metric Anomalies** dashboard
shows observed p95 latency, the robust expected value and adaptive bounds,
deviation score, mature breach state, and interval span volume. The provisioned
**Sustained adaptive p95 latency anomaly** rule changes to Alerting after three
simulated breached intervals plus Grafana's 10-second `for` period.

Useful endpoints: Grafana `:3000`, Mimir `:9009`, Tempo `:3200`, Loki `:3100`,
Prometheus `:9090`, simulator metrics `:8000/metrics`, and OTLP gRPC/HTTP
receiver ports `4319` / `4320` on the host.

Stop the stack with `docker compose down`. Add `-v` only when you intentionally
want to discard its persisted Grafana and telemetry state.

## What is simulated versus production-ready plumbing

The Python simulator directly exposes detector outputs so that the alert policy
and UI can be exercised immediately. In production, a small detector service
would read interval aggregates from Mimir (or the streaming aggregation path),
run `AdaptiveSpanDetector.evaluate`, and remote-write these same five metrics:

- `span_metric_value`
- `span_metric_expected`
- `span_metric_lower_bound` / `span_metric_upper_bound`
- `span_metric_anomaly_score`
- `span_metric_breach`

The included Collector is the real ingestion shape: it receives OTLP spans,
sends traces to Tempo, derives service/route span metrics through the
`spanmetrics` connector, and remote-writes them to Mimir. Point your services'
OTLP endpoint at `http://localhost:4320` (or gRPC `localhost:4319`) during a
local test. Do not put unbounded route, user, request, or trace labels in the
spanmetrics dimensions.

Loki is included for log correlation. Add your normal agent/OTel filelog path
and correlate alert timestamps with logs and Tempo traces in Grafana. That
correlation is where an LLM assistant can safely help summarize evidence after
an alert, while the alert decision itself stays deterministic and auditable.

## Alert design

Grafana alerts only on the detector's mature `span_metric_breach` signal, not
on a raw static latency value. The detector already enforces historic baseline,
minimum sample volume, materiality, and three consecutive anomalous windows.
Grafana adds a short `for` period to defend against scrape and remote-write
jitter. Configure contact points and notification policies in Grafana after
validating the alert in this demo; no external notification channel is enabled
by default.
