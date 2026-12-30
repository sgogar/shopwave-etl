#!/usr/bin/env bash
# Show the evidence for each deliverable.
. "$(dirname "$0")/common.sh"

step "1. Files validated on arrival"
gcloud storage ls --recursive "gs://$PROCESSED/sales/" "gs://$REJECTED/**" || true

if have gcloud composer environments describe "$COMPOSER_ENV" --location="$REGION"; then
  step "2. DAG runs"
  gcloud composer environments run "$COMPOSER_ENV" --location="$REGION" dags list-runs -- shopwave_daily || true
fi

step "3. Streaming: stored messages and dead letters"
sql "SELECT 'stored' AS outcome, COUNT(*) AS messages, MAX(publish_time) AS latest
     FROM shopwave_raw.order_events WHERE publish_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
     UNION ALL
     SELECT 'dead letter', COUNT(*), MAX(publish_time) FROM shopwave_ops.order_dead_letters"
sql "SELECT SUBSTR(data, 1, 60) AS message,
       SUBSTR(JSON_VALUE(attributes, '$.CloudPubSubDeadLetterSourceDeliveryErrorMessage'), 1, 90) AS why
     FROM shopwave_ops.order_dead_letters ORDER BY publish_time DESC LIMIT 5"

step "4. Reconciliation: the difference must be 0"
sql_file bigquery/reconciliation.sql

step "5. Dashboard: open this link to create it"
base="https://datastudio.google.com/reporting/create?r.reportName=ShopWave%20Daily%20Sales"
echo "$base&ds.connector=bigQuery&ds.type=TABLE&ds.projectId=$PROJECT_ID&ds.datasetId=shopwave_curated&ds.tableId=daily_sales_report"
