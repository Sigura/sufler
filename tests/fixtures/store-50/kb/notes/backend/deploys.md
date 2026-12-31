---
tags: [deploy, release]
scope: company
---
# Deploys

## Release train

Releases go out every Tuesday at 11:00. The code freeze starts on Monday evening, and only fixes for the train are merged after it.

## Rollback

The previous container image stays tagged as last-good. A revert is one run of the deploy job with that tag and takes under five minutes.

## Feature flags

New features ship dark behind a flag. A flag is removed within two releases after it reaches all users.

## Canary

A new build first takes 5 percent of the traffic for 30 minutes. Its error rate and latency are compared with the old build before it goes wider.

## Hotfix

A hotfix branches from the release tag, needs two reviewers and is deployed outside the train, with a note in the release channel.
