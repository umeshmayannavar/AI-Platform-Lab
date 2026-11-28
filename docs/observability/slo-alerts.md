# Initial SLOs and Prometheus Alerts

## Status and scope

These are provisional starting targets for the local AI Platform Lab. They are not measured achievements and make no claim about historical reliability. Evaluate them after Prometheus has retained enough continuous data and tune them using observed traffic and latency.

The API SLO calculations exclude `/metrics`, `/health`, and `/ready`. The API middleware records Prometheus scrapes at `/metrics` as requests, so leaving operational endpoints in the user-facing denominator would skew low-volume results. HTTP 4xx responses are treated as client errors, not service failures.

## Initial SLO targets

| SLO | Provisional target | Measurement window |
| --- | --- | --- |
| API scrape availability | At least 99% | Rolling 7 days |
| User-facing API success | At least 99% | Rolling 7 days |
| Completed user-facing API latency | At least 95% at or below 10 seconds | Rolling 7 days |
| LLM call success | At least 99% | Rolling 7 days |

### API scrape availability

```promql
avg_over_time(up{job="ai-platform-api"}[7d])
```

Prometheus creates `up` for the `ai-platform-api` scrape job. `avg_over_time` measures scrape success over the `up` samples that exist; if the target disappears entirely, the query may return no data instead of counting the missing period as downtime. `AIPlatformApiTargetMissing` separately detects an absent target. This SLI measures whether Prometheus can scrape `api:8000/metrics`; it does not measure successful user requests or dependency health, so scrape availability is not full service health.

The API's `/health` endpoint is a lightweight liveness check and remains independent of downstream services. `/ready` checks LiteLLM at `/health/readiness` and Qdrant at `/readyz` using bounded HTTP probes. It returns HTTP 200 when both are reachable and HTTP 503 if either is unavailable. Readiness confirms those services respond; it does not guarantee model inference will succeed or that the configured Qdrant collection exists. Ollama is not probed directly because the API reaches it through LiteLLM.

### User-facing API success

```promql
1 - ((sum(increase(ai_platform_requests_total{status=~"5..", path!~"^/(metrics|health|ready)$"}[7d])) + sum(increase(ai_platform_request_errors_total{path!~"^/(metrics|health|ready)$"}[7d]))) / (sum(increase(ai_platform_requests_total{path!~"^/(metrics|health|ready)$"}[7d])) + sum(increase(ai_platform_request_errors_total{path!~"^/(metrics|health|ready)$"}[7d]))))
```

`ai_platform_requests_total` counts responses returned through the middleware and carries `method`, `path`, and `status` labels. Server-side failures are 5xx responses plus unhandled exceptions from `ai_platform_request_errors_total`, which carries `method` and `path`. The unhandled-exception path increments that error counter and re-raises before incrementing the response counter, so adding it to both numerator and denominator includes the failed request without double-counting it. HTTP 4xx responses remain in the denominator but not the failure numerator.

If the denominator is zero for the window, treat the SLI as no data rather than a successful SLO.

### Completed user-facing API latency

```promql
sum(increase(ai_platform_request_duration_seconds_bucket{le="10.0", path!~"^/(metrics|health|ready)$"}[7d])) / sum(increase(ai_platform_request_duration_seconds_count{path!~"^/(metrics|health|ready)$"}[7d]))
```

This measures the fraction of completed API responses at or below 10 seconds. The API duration histogram is `ai_platform_request_duration_seconds`, with `method` and `path` labels. It has no status label, so the SLI includes returned 4xx and 5xx responses. Unhandled exceptions are not recorded in this histogram and are represented only in the separate API error counter.

If no responses are observed in the window, treat the SLI as no data.

The histogram uses the default buckets from the pinned `prometheus_client==0.26.0`; 10 seconds is the largest finite bucket, followed by `+Inf`. Therefore this SLO measures whether a response falls at or below the 10-second boundary, not a more precise latency distribution above it.

### LLM call success

```promql
1 - (sum(increase(ai_platform_llm_request_errors_total[7d])) / sum(increase(ai_platform_llm_requests_total[7d])))
```

`ai_platform_llm_requests_total` increments before each LLM request; `ai_platform_llm_request_errors_total` increments when the call raises an exception. Both have no labels. If there are no LLM requests in the window, the ratio is undefined and must be treated as insufficient data, not as a successful SLO.

## Prometheus alert rules

Alert rules are in `docker/prometheus/rules/ai-platform-alerts.yml`. Prometheus evaluates them using the default one-minute evaluation interval because none is specified in `docker/prometheus/prometheus.yml`.

| Alert | Severity | Condition | Duration | Troubleshooting |
| --- | --- | --- | --- | --- |
| `AIPlatformApiTargetDown` | critical | `up{job="ai-platform-api"} == 0` | 2m | Check the API container and logs; verify `api:8000/metrics` is reachable from Prometheus over the Compose network. |
| `AIPlatformApiTargetMissing` | critical | `absent(up{job="ai-platform-api"})` | 2m | Check the `ai-platform-api` job and `api:8000` target in `docker/prometheus/prometheus.yml`. |
| `AIPlatformApiErrorRatioHigh` | warning | User-facing 5xx plus unhandled exception ratio exceeds 5%; total request rate exceeds 0.1 requests/second. | 10m | Inspect API logs and recent 5xx responses, then check LiteLLM, Ollama, and Qdrant availability. |
| `AIPlatformApiSlowResponses` | warning | Fewer than 95% of completed user-facing responses are at or below 10 seconds; completed response rate exceeds 0.1/second. | 10m | Inspect API latency and API, LiteLLM, Ollama, and Qdrant logs. Unhandled exceptions are not in the latency histogram. |
| `AIPlatformLlmErrorRatioHigh` | warning | LLM error ratio exceeds 5%; LLM request rate exceeds 0.05 requests/second. | 10m | Inspect API and LiteLLM logs, verify the chat model alias, and check Ollama health and model availability. |

The API ratio guard requires over 0.1 user-facing requests per second (about 30 events per five minutes). The LLM guard requires over 0.05 LLM requests per second (about 15 calls per five minutes). These guards reduce alerts based on a small denominator; they do not represent traffic forecasts.

## Severity definitions

- **Critical:** The API metrics target is absent or continuously failing to scrape; operator attention is needed to restore monitoring and service access.
- **Warning:** A measured API or LLM reliability/latency threshold is breached while the minimum traffic guard is met; investigate the relevant service and dependencies.

## Validation

With `promtool` installed locally, validate the rule file and Compose syntax with:

```bash
promtool check rules docker/prometheus/rules/ai-platform-alerts.yml
docker compose config --quiet
```

The Prometheus configuration refers to the rule path as it appears inside the container. Validate that full config and its mounted rule file with the Prometheus Compose image, whether or not `promtool` is installed locally:

```bash
docker compose run --rm --no-deps --entrypoint promtool prometheus check config /etc/prometheus/prometheus.yml
docker compose run --rm --no-deps --entrypoint promtool prometheus check rules /etc/prometheus/rules/ai-platform-alerts.yml
```

Automated alert-rule tests are defined in `tests/prometheus/ai-platform-alerts_test.yml`. They use deterministic input series to verify alert timing, firing and recovery behavior, ratio thresholds, and traffic guards. Run them from the repository root with the existing Prometheus image:

```bash
docker run --rm \
  --volume "$PWD:/workspace:ro" \
  --workdir /workspace \
  --entrypoint promtool \
  prom/prometheus:latest \
  test rules tests/prometheus/ai-platform-alerts_test.yml
```

This starts only a one-off Prometheus tool container and does not start or depend on the AI Platform Compose services. Do not infer that the SLOs are met from passing rule tests; the tests validate rule behavior against synthetic series.

## Limitations and notifications

- No historical traffic was used to choose or claim these targets; tune the provisional thresholds after observing representative use.
- The API latency histogram does not record unhandled exceptions and cannot distinguish response status because it has no `status` label.
- `up` measures scrape reachability only. `/ready` currently does not verify dependencies.
- LLM metrics have no model labels. Embedding and retrieval metrics do not have dedicated error counters, so component error-rate SLOs for them are not currently available.
- The Prometheus service mounts `prometheus-data` at `/prometheus` to retain samples across container recreation. No retention override is configured; Prometheus defaults to 15 days. A rolling 7-day SLO requires at least seven days of continuous retained data.
- Alertmanager, Grafana alerting rules, contact points, and notification integrations are not configured. Prometheus can evaluate and display these alert rules, but no notifications are delivered.
- CPU and memory utilization are not instrumented and are out of scope.
