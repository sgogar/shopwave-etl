#!/usr/bin/env bash
# Build everything except Composer. Costs cents. Safe to run again after a change.
. "$(dirname "$0")/common.sh"

step "Google's beta add-on for the CLI (needed for the Pub/Sub account and email alerts)"
if [ -n "$(gcloud components list --filter='id=beta AND state.name="Not Installed"' --format='value(id)' 2>/dev/null)" ]; then
  gcloud components install beta
fi

step "APIs"
gcloud services enable artifactregistry.googleapis.com bigquery.googleapis.com cloudbuild.googleapis.com \
  cloudscheduler.googleapis.com composer.googleapis.com iam.googleapis.com logging.googleapis.com \
  monitoring.googleapis.com pubsub.googleapis.com run.googleapis.com secretmanager.googleapis.com \
  storage.googleapis.com
NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
SA_PUBSUB="service-$NUMBER@gcp-sa-pubsub.iam.gserviceaccount.com"
retry gcloud beta services identity create --service=pubsub.googleapis.com
SA_STORAGE="$(gcloud storage service-agent | tr -d '[:space:]')"   # gcloud prints spaces around the name

step "Buckets"
for bucket in "$LANDING" "$PROCESSED" "$REJECTED"; do
  have gcloud storage buckets describe "gs://$bucket" || gcloud storage buckets create "gs://$bucket" \
    --location="$REGION" --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=0
done
gcloud storage buckets update "gs://$LANDING"   --lifecycle-file=scripts/lifecycle-30-days.json
gcloud storage buckets update "gs://$REJECTED"  --lifecycle-file=scripts/lifecycle-30-days.json
gcloud storage buckets update "gs://$PROCESSED" --lifecycle-file=scripts/lifecycle-90-days.json

step "Service accounts: one per role, each with only what it needs"
for name in run caller composer build; do
  have gcloud iam service-accounts describe "shopwave-$name@$PROJECT_ID.iam.gserviceaccount.com" ||
    gcloud iam service-accounts create "shopwave-$name" --display-name="ShopWave $name"
done
project_role() { retry gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$1" --role="$2" --condition=None --format=none; }
bucket_role()  { retry gcloud storage buckets add-iam-policy-binding "gs://$1" --member="serviceAccount:$2" --role="$3" --format=none; }
project_role "$SA_BUILD"    roles/cloudbuild.builds.builder
project_role "$SA_COMPOSER" roles/composer.worker
project_role "$SA_COMPOSER" roles/bigquery.jobUser
project_role "$SA_COMPOSER" roles/run.viewer
bucket_role "$LANDING"   "$SA_RUN" roles/storage.objectUser
bucket_role "$PROCESSED" "$SA_RUN" roles/storage.objectUser
bucket_role "$REJECTED"  "$SA_RUN" roles/storage.objectUser
bucket_role "$LANDING"   "$SA_COMPOSER" roles/storage.objectViewer
bucket_role "$PROCESSED" "$SA_COMPOSER" roles/storage.objectViewer

# These four do not depend on each other, so they run at the same time.
warehouse() {
  retry sql_file bigquery/ddl.sql
  bqx load --replace --source_format=CSV --skip_leading_rows=1 shopwave_curated.dim_store \
    app/shopwave/seeds/dim_store.csv store_id:STRING,store_name:STRING,channel:STRING,city:STRING,region:STRING
  bqx load --replace --source_format=CSV --skip_leading_rows=1 shopwave_curated.dim_product \
    app/shopwave/seeds/dim_product.csv product_id:STRING,product_name:STRING,category:STRING,list_price:NUMERIC
  sql_file bigquery/live_view.sql
  grants=""
  for dataset in $DATASETS; do
    grants="$grants GRANT \`roles/bigquery.dataEditor\` ON SCHEMA $dataset TO 'serviceAccount:$SA_COMPOSER';"
  done
  for dataset in shopwave_raw shopwave_ops; do
    grants="$grants GRANT \`roles/bigquery.dataEditor\` ON SCHEMA $dataset TO 'serviceAccount:$SA_PUBSUB';"
  done
  retry sql "$grants"
}
secrets() {
  have gcloud secrets describe shopwave-validation-config ||
    printf '{"max_bad_row_ratio": 0.10, "max_quantity": 500, "max_file_mb": 50}' |
      gcloud secrets create shopwave-validation-config --data-file=-
  have gcloud secrets describe shopwave-orders-api-key ||
    openssl rand -hex 24 | gcloud secrets create shopwave-orders-api-key --data-file=-   # never shown on screen
  for secret in shopwave-validation-config shopwave-orders-api-key; do
    retry gcloud secrets add-iam-policy-binding "$secret" --member="serviceAccount:$SA_RUN" \
      --role=roles/secretmanager.secretAccessor --format=none
  done
}
topics() {
  for topic in shopwave-landing shopwave-landing-dlq shopwave-orders-dlq; do
    have gcloud pubsub topics describe "$topic" || gcloud pubsub topics create "$topic"
  done
  # Keeping 7 days of messages is what makes a replay possible.
  have gcloud pubsub topics describe shopwave-orders ||
    gcloud pubsub topics create shopwave-orders --message-retention-duration=7d
  topic_publisher() { retry gcloud pubsub topics add-iam-policy-binding "$1" --member="serviceAccount:$2" --role=roles/pubsub.publisher --format=none; }
  topic_publisher shopwave-orders      "$SA_RUN"
  topic_publisher shopwave-landing     "$SA_STORAGE"
  topic_publisher shopwave-landing-dlq "$SA_PUBSUB"
  topic_publisher shopwave-orders-dlq  "$SA_PUBSUB"
}
image() {
  have gcloud artifacts repositories describe shopwave --location="$REGION" ||
    gcloud artifacts repositories create shopwave --location="$REGION" --repository-format=docker
  retry gcloud builds submit app --config=app/cloudbuild.yaml --substitutions="_IMAGE=$IMAGE" \
    --service-account="projects/$PROJECT_ID/serviceAccounts/$SA_BUILD"
}
step "At the same time: BigQuery tables, secrets, topics, container image"
LOGS="$(mktemp -d)"
PIDS=""
for part in warehouse secrets topics image; do
  ( "$part" ) > "$LOGS/$part" 2>&1 &
  PIDS="$PIDS $part:$!"
done
FAILED=""
for entry in $PIDS; do
  if wait "${entry#*:}"; then echo "${entry%%:*}: done"
  else FAILED="$FAILED ${entry%%:*}"; echo "${entry%%:*}: FAILED"; tail -40 "$LOGS/${entry%%:*}"; fi
done
rm -rf "$LOGS"
[ -z "$FAILED" ] || die "These parts failed:$FAILED. Fix the cause and run this script again."

step "Cloud Run service and job"
ENV_VARS="LANDING_BUCKET=$LANDING,PROCESSED_BUCKET=$PROCESSED,REJECTED_BUCKET=$REJECTED,ORDERS_TOPIC=projects/$PROJECT_ID/topics/shopwave-orders"
SECRETS="VALIDATION_CONFIG=shopwave-validation-config:latest,ORDERS_API_KEY=shopwave-orders-api-key:latest"
gcloud run deploy shopwave-api --image="$IMAGE" --region="$REGION" --service-account="$SA_RUN" \
  --no-allow-unauthenticated --memory=512Mi --concurrency=8 --max-instances=3 --timeout=120 \
  --set-env-vars="$ENV_VARS" --set-secrets="$SECRETS"
gcloud run jobs deploy shopwave-validate --image="$IMAGE" --region="$REGION" --service-account="$SA_RUN" \
  --command=python --args=-m,shopwave.job,--date,2026-01-01 --max-retries=1 --task-timeout=600 \
  --set-env-vars="$ENV_VARS" --set-secrets="$SECRETS"
URL="$(gcloud run services describe shopwave-api --region="$REGION" --format='value(status.url)')"
retry gcloud run services add-iam-policy-binding shopwave-api --region="$REGION" \
  --member="serviceAccount:$SA_CALLER" --role=roles/run.invoker --format=none
gcloud run services add-iam-policy-binding shopwave-api --region="$REGION" \
  --member="user:$(gcloud config get-value account 2>/dev/null)" --role=roles/run.invoker --format=none
retry gcloud run jobs add-iam-policy-binding shopwave-validate --region="$REGION" \
  --member="serviceAccount:$SA_COMPOSER" --role=roles/run.jobsExecutorWithOverrides --format=none

step "Batch trigger: file lands -> Pub/Sub -> Cloud Run"
have gcloud pubsub subscriptions describe shopwave-landing-push ||
  gcloud pubsub subscriptions create shopwave-landing-push --topic=shopwave-landing \
    --push-endpoint="$URL/events/gcs" --push-auth-service-account="$SA_CALLER" --push-auth-token-audience="$URL" \
    --ack-deadline=120 --min-retry-delay=10s --max-retry-delay=300s \
    --dead-letter-topic=shopwave-landing-dlq --max-delivery-attempts=10
have gcloud pubsub subscriptions describe shopwave-landing-dlq-pull ||
  gcloud pubsub subscriptions create shopwave-landing-dlq-pull --topic=shopwave-landing-dlq
if ! gcloud storage buckets notifications list "gs://$LANDING" 2>/dev/null | grep -q shopwave-landing; then
  retry gcloud storage buckets notifications create "gs://$LANDING" --topic=shopwave-landing \
    --event-types=OBJECT_FINALIZE --payload-format=none
fi

step "Streaming path: orders -> BigQuery, failures -> dead-letter topic"
have gcloud pubsub subscriptions describe shopwave-orders-bq ||
  retry gcloud pubsub subscriptions create shopwave-orders-bq --topic=shopwave-orders \
    --bigquery-table="$PROJECT_ID.shopwave_raw.order_events" --use-table-schema --drop-unknown-fields --write-metadata \
    --dead-letter-topic=shopwave-orders-dlq --max-delivery-attempts=5
have gcloud pubsub subscriptions describe shopwave-orders-dlq-bq ||
  retry gcloud pubsub subscriptions create shopwave-orders-dlq-bq --topic=shopwave-orders-dlq \
    --bigquery-table="$PROJECT_ID.shopwave_ops.order_dead_letters" --write-metadata
have gcloud pubsub subscriptions describe shopwave-orders-dlq-pull ||
  gcloud pubsub subscriptions create shopwave-orders-dlq-pull --topic=shopwave-orders-dlq
# Pub/Sub needs this to take a message off the subscription and forward it.
for subscription in shopwave-landing-push shopwave-orders-bq; do
  retry gcloud pubsub subscriptions add-iam-policy-binding "$subscription" \
    --member="serviceAccount:$SA_PUBSUB" --role=roles/pubsub.subscriber --format=none
done

step "Schedules: test orders every 5 minutes, store files every day at 05:00 UTC"
schedule() {   # name, cron, path
  local verb=create
  have gcloud scheduler jobs describe "$1" --location="$REGION" && verb=update
  retry gcloud scheduler jobs "$verb" http "$1" --location="$REGION" --schedule="$2" --time-zone=Etc/UTC \
    --uri="$URL$3" --http-method=POST --oidc-service-account-email="$SA_CALLER" --oidc-token-audience="$URL"
}
schedule shopwave-simulate-orders "*/5 * * * *" "/simulate/orders?count=25"
schedule shopwave-simulate-stores "0 5 * * *"   "/simulate/stores"

if [ -n "${ALERT_EMAIL:-}" ]; then
  step "Email alerts"
  CHANNEL="$(gcloud beta monitoring channels list --filter='displayName="ShopWave alerts"' --format='value(name)' | head -1)"
  [ -n "$CHANNEL" ] || CHANNEL="$(gcloud beta monitoring channels create --display-name="ShopWave alerts" \
    --type=email --channel-labels="email_address=$ALERT_EMAIL" --format='value(name)')"
  for policy in monitoring/*.json; do
    title="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["displayName"])' "$policy")"
    [ -n "$(gcloud monitoring policies list --filter="displayName=\"$title\"" --format='value(name)')" ] ||
      gcloud monitoring policies create --policy-from-file="$policy" --notification-channels="$CHANNEL"
  done
fi

echo; echo "Done. Service: $URL"
echo "Next: scripts/02_composer.sh (starts the expensive part) or scripts/03_demo.sh"
