#!/usr/bin/env bash
set -euo pipefail
OPS_URL="${OPS_URL:-http://127.0.0.1:8000}"
OPS_TOKEN="${OPS_TOKEN:-local-ops-token}"
curl --fail-with-body --silent --show-error "$OPS_URL/api/lab/fault" \
  -H "Authorization: Bearer $OPS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"mode":"errors"}'
curl --fail-with-body --silent --show-error "$OPS_URL/api/lab/detect" \
  -H "Authorization: Bearer $OPS_TOKEN" -H 'Content-Type: application/json' -d '{}'
printf '\nOpen %s to review evidence and approve the lab recovery.\n' "$OPS_URL"
