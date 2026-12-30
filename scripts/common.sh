# Shared settings and helpers. Other scripts source this file; do not run it directly.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

die()  { echo "ERROR: $*" >&2; exit 1; }
step() { printf '\n==> %s\n' "$*"; }
have() { "$@" >/dev/null 2>&1; }

# New service accounts and permissions can take a minute to reach every Google service.
retry() {
  local attempt
  for attempt in 1 2 3 4 5 6; do
    "$@" && return 0
    [ "$attempt" = 6 ] || { echo "    not ready yet, trying again in 15 seconds"; sleep 15; }
  done
  return 1
}

[ -f settings.env ] || die "settings.env not found. Copy settings.env.example to settings.env and fill it in."
. ./settings.env
[ -n "${PROJECT_ID:-}" ] || die "PROJECT_ID is empty in settings.env"
REGION="${REGION:-us-central1}"
have command -v gcloud || die "The Google Cloud CLI is not installed."

# Applies to these scripts only. Your default gcloud project stays as it is.
export CLOUDSDK_CORE_PROJECT="$PROJECT_ID" CLOUDSDK_CORE_DISABLE_PROMPTS=1
bqx() { bq --project_id="$PROJECT_ID" --location="$REGION" --headless "$@"; }
sql() { bqx query --use_legacy_sql=false --format=pretty "$@"; }
sql_file() { sql < "$1"; }   # a function, so that retry opens the file again each time

LANDING="$PROJECT_ID-landing"
PROCESSED="$PROJECT_ID-processed"
REJECTED="$PROJECT_ID-rejected"
DATASETS="shopwave_raw shopwave_staging shopwave_curated shopwave_ops"
SA_RUN="shopwave-run@$PROJECT_ID.iam.gserviceaccount.com"
SA_CALLER="shopwave-caller@$PROJECT_ID.iam.gserviceaccount.com"
SA_COMPOSER="shopwave-composer@$PROJECT_ID.iam.gserviceaccount.com"
SA_BUILD="shopwave-build@$PROJECT_ID.iam.gserviceaccount.com"
IMAGE="$REGION-docker.pkg.dev/$PROJECT_ID/shopwave/app:latest"
COMPOSER_ENV=shopwave
