#!/usr/bin/env bash
# Create the project, connect billing and set a budget alert.
# Usage: scripts/00_project.sh BILLING_ACCOUNT_ID
#        (list yours with: gcloud billing accounts list)
. "$(dirname "$0")/common.sh"
BILLING="${1:-}"
[ -n "$BILLING" ] || die "Give your billing account id. List them with: gcloud billing accounts list"

step "Project $PROJECT_ID"
have gcloud projects describe "$PROJECT_ID" || gcloud projects create "$PROJECT_ID" --name="ShopWave ETL"

step "Billing"
retry gcloud billing projects link "$PROJECT_ID" --billing-account="$BILLING"

step "Budget alert at ${BUDGET:-25}"
gcloud services enable billingbudgets.googleapis.com
if [ -n "$(gcloud billing budgets list --billing-account="$BILLING" --billing-project="$PROJECT_ID" \
      --filter="displayName=shopwave-$PROJECT_ID" --format='value(name)' 2>/dev/null)" ]; then
  echo "already there"
else
  retry gcloud billing budgets create --billing-account="$BILLING" --billing-project="$PROJECT_ID" \
    --display-name="shopwave-$PROJECT_ID" --budget-amount="${BUDGET:-25}" \
    --filter-projects="projects/$PROJECT_ID" --credit-types-treatment=exclude-all-credits \
    --threshold-rule=percent=0.25 --threshold-rule=percent=0.5 --threshold-rule=percent=1.0
fi
echo; echo "Done. Next: scripts/01_setup.sh"
