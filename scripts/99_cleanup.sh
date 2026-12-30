#!/usr/bin/env bash
# Usage: scripts/99_cleanup.sh composer   delete Composer only (the main cost), keep the rest
#        scripts/99_cleanup.sh project    delete the whole project: nothing is left to bill
. "$(dirname "$0")/common.sh"
MODE="${1:-}"
case "$MODE" in composer|project) ;; *) die "Say what to delete: composer or project" ;; esac

echo "This permanently deletes: $MODE in $PROJECT_ID"
[ "$MODE" = composer ] || echo "All data, code and dashboards' source tables go with it."
printf 'Type the project id to continue: '
read -r answer
[ "$answer" = "$PROJECT_ID" ] || die "Not confirmed. Nothing was deleted."

if have gcloud composer environments describe "$COMPOSER_ENV" --location="$REGION"; then
  step "Delete the Composer environment (several minutes)"
  BUCKET="$(gcloud composer environments describe "$COMPOSER_ENV" --location="$REGION" --format='value(config.dagGcsPrefix)')"
  gcloud composer environments delete "$COMPOSER_ENV" --location="$REGION"
  # Google keeps this bucket when the environment goes, so delete it here.
  gcloud storage rm --recursive "${BUCKET%/dags}"
fi

if [ "$MODE" = project ]; then
  step "Delete the project"
  gcloud projects delete "$PROJECT_ID"
  gcloud projects describe "$PROJECT_ID" --format='value(lifecycleState)'
  echo "DELETE_REQUESTED means billing has stopped. Google removes the data after about 30 days."
else
  step "Composer environments left (should be none)"
  gcloud composer environments list --locations="$REGION"
  # The simulators would keep adding data, so pause them too.
  for job in shopwave-simulate-orders shopwave-simulate-stores; do
    gcloud scheduler jobs pause "$job" --location="$REGION" || true
  done
fi
