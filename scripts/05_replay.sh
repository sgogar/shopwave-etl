#!/usr/bin/env bash
# Deliver past orders again, for example after fixing a bug. Duplicates are expected:
# staging removes them, so sales totals do not change.
# Usage: scripts/05_replay.sh 2026-12-28T10:00:00Z    (at most 7 days ago)
. "$(dirname "$0")/common.sh"
[ -n "${1:-}" ] || die "Give a start time, for example 2026-12-28T10:00:00Z"
gcloud pubsub subscriptions seek shopwave-orders-bq --time="$1"
echo "Every order published since $1 is being delivered again."
