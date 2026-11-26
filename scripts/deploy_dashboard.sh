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

ACCOUNT_ID="58f19c8f9d2ee737189eafa2fd52bbde"

# Local config (.env holds DASHBOARD_WORKER_URL / DASHBOARD_SYNC_TOKEN).
if [[ -f "$PROJECT_ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  . "$PROJECT_ROOT/.env"
  set +a
fi

SURROGATE="$("$PROJECT_ROOT/.venv/bin/python" - <<'PYEOF'
import sys
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import dynamic_credential_entry

entry = dynamic_credential_entry("custom.cloudflare")
sys.stdout.write(str(entry["surrogate"]))
PYEOF
)"
export CLOUDFLARE_API_TOKEN="$SURROGATE"
export CLOUDFLARE_ACCOUNT_ID="$ACCOUNT_ID"

echo "deploying Pages frontend (project: pfterm)..."
npx --yes wrangler pages deploy dashboard/frontend --project-name pfterm

echo "deploying Worker (pf-term-api)..."
(cd dashboard/cloudflare-worker && npx --yes wrangler deploy)

echo "dashboard redeployed: https://pfterm.pages.dev / ${DASHBOARD_WORKER_URL:-https://pf-term-api.bigtimetreat.workers.dev}"
