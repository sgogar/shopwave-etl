#!/usr/bin/env bash
# Create the Composer environment and upload the DAG.
# About 25 minutes. It costs money every hour until you delete it:
#   scripts/99_cleanup.sh composer
# Run again after changing the DAG or SQL: it only uploads the files.
. "$(dirname "$0")/common.sh"

if ! have gcloud composer environments describe "$COMPOSER_ENV" --location="$REGION"; then
  step "Composer environment (about 25 minutes)"
  gcloud composer environments create "$COMPOSER_ENV" --location="$REGION" \
    --image-version=composer-3-airflow-3 --service-account="$SA_COMPOSER" --environment-size=small \
    --scheduler-count=1 --scheduler-cpu=0.5 --scheduler-memory=2.5GB --scheduler-storage=2GB \
    --dag-processor-count=1 --dag-processor-cpu=0.5 --dag-processor-memory=2GB --dag-processor-storage=1GB \
    --triggerer-count=1 --triggerer-cpu=0.5 --triggerer-memory=2GB \
    --web-server-cpu=1 --web-server-memory=2.5GB --web-server-storage=2GB \
    --worker-cpu=1 --worker-memory=2GB --worker-storage=2GB --min-workers=1 --max-workers=2 \
    --env-variables="SHOPWAVE_PROJECT=$PROJECT_ID,SHOPWAVE_REGION=$REGION,SHOPWAVE_LANDING=$LANDING,SHOPWAVE_PROCESSED=$PROCESSED"
fi

step "Upload the DAG"
DAGS="$(gcloud composer environments describe "$COMPOSER_ENV" --location="$REGION" --format='value(config.dagGcsPrefix)')"
gcloud storage rsync dags "$DAGS" --recursive --exclude='.*__pycache__.*'

echo; echo "Airflow: $(gcloud composer environments describe "$COMPOSER_ENV" --location="$REGION" --format='value(config.airflowUri)')"
echo "The DAG appears there within a few minutes. Next: scripts/03_demo.sh"
