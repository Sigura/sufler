---
tags: [monitoring]
scope: company
---
# Observability

## Metrics

Services export Prometheus metrics. The booking API has an SLO of 99.9 percent of requests answered under 300 ms.

## Logs

Logs are structured JSON, kept for 14 days and never hold personal data.

## Tracing

OpenTelemetry traces cover every service; 10 percent of requests are sampled, and every error is kept.

## Alerts

A page goes out only for symptoms users feel, measured as SLO burn rate, not for every high CPU.

## Dashboards

Each service has one dashboard with its owner at the top and links to the runbook.
