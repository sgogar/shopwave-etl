#!/usr/bin/env bash
# Send three days of data through both paths, then run the DAG for each day (if Composer exists).
# Usage: scripts/03_demo.sh [LAST_DAY]    LAST_DAY is YYYY-MM-DD, default yesterday (UTC)
. "$(dirname "$0")/common.sh"
DAYS="$(python3 - "${1:-}" <<'PY'
import sys
from datetime import date, datetime, timedelta, timezone
last = date.fromisoformat(sys.argv[1]) if sys.argv[1] else datetime.now(timezone.utc).date() - timedelta(days=1)
print(*(last - timedelta(days=n) for n in (2, 1, 0)))
PY
)"

step "Batch: upload store files, as the store managers would"
rm -rf build/landing
PYTHONPATH=app python3 -B -m shopwave.generator --date "${DAYS%% *}" --days 3 --out build/landing
gcloud storage cp --recursive build/landing/sales "gs://$LANDING/"

step "Streaming: publish orders for the same days, and some for right now"
URL="$(gcloud run services describe shopwave-api --region="$REGION" --format='value(status.url)')"
TOKEN="$(gcloud auth print-identity-token)"
post() { printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" | curl -sS --fail-with-body --retry 3 -K - -X POST "$URL$1"; }
for day in $DAYS; do post "/simulate/orders?count=500&date=$day"; done
post "/simulate/orders?count=100"

if have gcloud composer environments describe "$COMPOSER_ENV" --location="$REGION"; then
  step "Run the DAG for each day"
  for day in $DAYS; do
    gcloud composer environments run "$COMPOSER_ENV" --location="$REGION" dags trigger -- \
      shopwave_daily --conf "{\"sales_date\": \"$day\"}"
  done
  echo "The runs go one after another, a few minutes each."
fi
echo; echo "Next: scripts/04_verify.sh"
