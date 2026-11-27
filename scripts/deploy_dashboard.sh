#!/usr/bin/env bash
# Redeploy the dashboard: Pages frontend + Worker (pf-term-api).
#
# Wrangler auth uses the Cloudflare credential-surrogate pattern: the
# surrogate is fetched via dynamic_credential_entry("custom.cloudflare")
# and passed to wrangler subprocesses as CLOUDFLARE_API_TOKEN together
# with CLOUDFLARE_ACCOUNT_ID. The real token never appears in this repo,
# in arguments, or in logs.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

# Account id resolution (no personal account id is committed to this repo):
#   1. $CLOUDFLARE_ACCOUNT_ID, if exported;
#   2. a local, never-committed .cloudflare-account-id file in the project root;
#   3. otherwise stop and say so (see SETUP.md, "Publish the dashboard").
ACCOUNT_ID="${CLOUDFLARE_ACCOUNT_ID:-}"
if [[ -z "$ACCOUNT_ID" && -f "$PROJECT_ROOT/.cloudflare-account-id" ]]; then
  ACCOUNT_ID="$(tr -d '[:space:]' < "$PROJECT_ROOT/.cloudflare-account-id")"
fi
if [[ -z "$ACCOUNT_ID" ]]; then
  echo "error: CLOUDFLARE_ACCOUNT_ID is not set and .cloudflare-account-id is missing (see SETUP.md)" >&2
  exit 1
fi

# Local config (.env holds DASHBOARD_WORKER_URL / DASHBOARD_SYNC_TOKEN).
if [[ -f "$PROJECT_ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  . "$PROJECT_ROOT/.env"
  set +a
fi

# Token resolution:
#   1. $CLOUDFLARE_API_TOKEN, if already exported (the normal case - see SETUP.md);
#   2. the original instance's Muse credential-surrogate helper, when present;
#   3. otherwise leave it unset: a `wrangler login` OAuth session also works.
if [[ -z "${CLOUDFLARE_API_TOKEN:-}" && -f /opt/muse/skills/custom-connector-setup/bin/dynamic_credentials.py ]]; then
SURROGATE="$("$PROJECT_ROOT/.venv/bin/python" - <<'PYEOF'
import sys
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import dynamic_credential_entry

entry = dynamic_credential_entry("custom.cloudflare")
sys.stdout.write(str(entry["surrogate"]))
PYEOF
)"
export CLOUDFLARE_API_TOKEN="$SURROGATE"
fi
export CLOUDFLARE_ACCOUNT_ID="$ACCOUNT_ID"

echo "deploying Pages frontend (project: pfterm)..."
npx --yes wrangler pages deploy dashboard/frontend --project-name pfterm

echo "deploying Worker (pf-term-api)..."
(cd dashboard/cloudflare-worker && npx --yes wrangler deploy)

echo "dashboard redeployed: https://pfterm.pages.dev / ${DASHBOARD_WORKER_URL:-https://pf-term-api.bigtimetreat.workers.dev}"
