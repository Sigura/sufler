---
tags: [api]
scope: company
---
# Public API

## Versioning

The version is in the URL, like /v2. An old version is served for 6 months after its deprecation notice.

## Rate limits

Each token may send 100 requests per minute. Above that the API answers 429 with a Retry-After header.

## Pagination

Lists use an opaque cursor, not page numbers. The page size is at most 200 items.

## Authentication

Services use the OAuth2 client credentials flow. An access token is valid for one hour and is never logged.

## Errors

Errors come as problem+json with a stable code and the trace id, so support can find the request.
