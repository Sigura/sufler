---
tags: [incident, on-call]
scope: company
---
# Incidents

## On-call

The rotation changes every Monday with a handover call. The pager escalates to the second person after 10 minutes without an acknowledgement.

## Severity levels

SEV1: customers cannot book. SEV2: booking works but is slow or partly broken. SEV3: internal tools only.

## Postmortem

Every SEV1 and SEV2 gets a blameless postmortem within 5 working days, with action items that each have an owner and a date.

## Status page

During a SEV1 the status page is updated at least every 30 minutes, even when there is nothing new to say.

## Payment outage of November

The payment provider timed out, our retries doubled the load and made it worse. A circuit breaker and retry budget fixed it.
