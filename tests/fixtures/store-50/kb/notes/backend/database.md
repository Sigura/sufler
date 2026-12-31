---
tags: [postgres, database]
scope: company
---
# Database

## Migrations

Migrations go forward only. A column is never dropped in the same release that stops using it: expand first, contract in a later release.

## Backups

A snapshot is taken every night and kept for 30 days. A restore into a scratch server is tested once a quarter.

## Replication lag

Read replicas can be up to 2 seconds behind. A read that must see the user's own write goes to the primary.

## Indexes

Indexes are created concurrently so the table stays writable. Check the plan with EXPLAIN ANALYZE before and after.

## Connection pool

PgBouncer runs in transaction mode with at most 200 server connections; services keep their own pools small.
