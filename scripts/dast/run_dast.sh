#!/usr/bin/env bash
# DAST on an isolated Compose stand (TEAM_PLAN 5.11-5.12): anonymous and authenticated
# ZAP passes, targeted manual checks, logs check, metadata for the findings register.
#
# Usage from the repository root:  scripts/dast/run_dast.sh
# Results:                         reports/dast/ (ignored by Git, uploaded as a CI artifact)
#
# Environment (all optional):
#   ZAP_IMAGE          ZAP container image; pin a digest for a release candidate
#                      (default ghcr.io/zaproxy/zaproxy:stable)
#   DAST_PROJECT       Compose project name of the stand (default transcribai-dast)
#   DAST_API_PORT      loopback port of the API on the host (default 18000)
#   DAST_PAYMENT_PORT  loopback port of the payment stub (default 18081)
#   DAST_KEEP_STAND=1  leave the stand running after the scan for manual follow-up
#
# Exit code: 0 when both ZAP plans completed, the scan session stayed valid and all
# manual checks passed. ZAP alerts do not fail the run: each one is triaged in
# docs/findings-register.md.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

ZAP_IMAGE=${ZAP_IMAGE:-ghcr.io/zaproxy/zaproxy:stable}
PROJECT=${DAST_PROJECT:-transcribai-dast}
API_PORT=${DAST_API_PORT:-18000}
PAYMENT_PORT=${DAST_PAYMENT_PORT:-18081}
OUT=reports/dast
BASE="http://127.0.0.1:${API_PORT}"
NETWORK="${PROJECT}_default"

for tool in docker python3 git; do
  command -v "$tool" >/dev/null || { echo "Required tool not found: $tool" >&2; exit 2; }
done
docker compose version >/dev/null

SECRETS=$(mktemp -d "${TMPDIR:-/tmp}/transcribai-dast.XXXXXXXX")
chmod 700 "$SECRETS"
ENV_FILE="$SECRETS/stand.env"
compose() { docker compose -p "$PROJECT" --env-file "$ENV_FILE" "$@"; }

cleanup() {
  status=$?
  if [ "${DAST_KEEP_STAND:-0}" = 1 ]; then
    echo "Stand kept. Stop it with: docker compose -p $PROJECT --env-file $ENV_FILE down -v"
  else
    compose down -v --remove-orphans >/dev/null 2>&1 || true
    rm -rf -- "$SECRETS"
  fi
  exit "$status"
}
trap cleanup EXIT

rm -rf -- "$OUT"
mkdir -p "$OUT/anonymous" "$OUT/authenticated" "$OUT/plans" "$OUT/meta"

# Throwaway secrets for this stand only: nothing from a developer .env, nothing in Git.
python3 - "$ENV_FILE" "$API_PORT" "$PAYMENT_PORT" <<'PY'
import os, secrets, sys
path, api_port, payment_port = sys.argv[1:]
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as out:
    out.write(f"TRANSCRIBO_DB_PASSWORD={secrets.token_hex(24)}\n")
    out.write(f"TRANSCRIBO_PAYMENT_WEBHOOK_SECRET={secrets.token_hex(32)}\n")
    out.write(f"TRANSCRIBO_API_PORT={api_port}\nTRANSCRIBO_PAYMENT_PORT={payment_port}\n")
    out.write("TRANSCRIBO_RECOGNIZER=stub\n")
PY

echo "== Version under test"
commit=$(git rev-parse HEAD)
printf '%s\n' "$commit" > "$OUT/meta/checked_commit.txt"
if [ -n "${GITHUB_SHA:-}" ]; then
  test "$commit" = "$GITHUB_SHA"
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "WARNING: tracked files differ from $commit; the result is not tied to a commit" | tee "$OUT/meta/dirty.txt"
  git status --porcelain --untracked-files=no >> "$OUT/meta/dirty.txt"
fi

echo "== Isolated stand ($PROJECT, API on $BASE)"
compose build
# API and worker both populate the same named volume on first creation.
compose --parallel 1 up --no-build --wait --wait-timeout 900
for service in api worker payment db; do
  container=$(compose ps -q "$service")
  printf '%s %s %s\n' "$service" "$(docker inspect --format '{{.Image}}' "$container")" \
    "$(docker inspect --format '{{.Config.Image}}' "$container")"
done > "$OUT/meta/images.txt"
cat "$OUT/meta/images.txt"

echo "== Test data and OpenAPI definition"
python3 scripts/dast/stand.py prepare --base "$BASE" --out "$OUT" --secrets "$SECRETS" --env-file "$ENV_FILE"
target() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$OUT/target.json" "$1"; }
printf 'JOB_ID=%s\nORDER_ID=%s\nWORKSPACE_ID=%s\n' \
  "$(target job_id)" "$(target order_id)" "$(target shared_workspace_id)" > "$SECRETS/targets.env"

echo "== ZAP ($ZAP_IMAGE)"
docker pull --quiet "$ZAP_IMAGE"
docker image inspect --format '{{.Id}} {{json .RepoDigests}}' "$ZAP_IMAGE" > "$OUT/meta/zap-image.txt"
cp dast/zap-anonymous.yaml dast/zap-authenticated.yaml dast/scope.md "$OUT/plans/"
(cd "$OUT/plans" && sha256sum zap-anonymous.yaml zap-authenticated.yaml) > "$OUT/meta/plans.sha256"
chmod -R a+rwX "$OUT"   # ZAP runs as uid 1000 inside its container

zap() {
  local pass=$1; shift
  docker run --rm --network "$NETWORK" -v "$PWD/$OUT:/zap/wrk:rw" --env-file "$SECRETS/targets.env" "$@" \
    "$ZAP_IMAGE" zap.sh -cmd -autorun "/zap/wrk/plans/zap-$pass.yaml" 2>&1 | tee "$OUT/$pass/zap.log"
}

failures=()
echo "== Pass 1: anonymous"
zap anonymous || failures+=("zap-anonymous")

echo "== Pass 2: authenticated (fresh session from /auth/login)"
python3 scripts/dast/stand.py login --base "$BASE" --out "$OUT/authenticated" --secrets "$SECRETS"
python3 scripts/dast/stand.py verify-session --base "$BASE" --out "$OUT/authenticated" --secrets "$SECRETS" \
  --label before || failures+=("session-before")
zap authenticated --env-file "$SECRETS/zap-auth.env" || failures+=("zap-authenticated")
python3 scripts/dast/stand.py verify-session --base "$BASE" --out "$OUT/authenticated" --secrets "$SECRETS" \
  --label after || failures+=("session-after")

echo "== Manual checks"
python3 scripts/dast/manual_checks.py --base "$BASE" --env-file "$ENV_FILE" --out "$OUT/manual" \
  --compose-project "$PROJECT" || failures+=("manual-checks")

# The scan token must not reach the artifact even if a ZAP rule echoes request headers.
if grep -rqF --file="$SECRETS/scan-token" "$OUT"; then
  grep -rlF --file="$SECRETS/scan-token" "$OUT" | while read -r leaked; do
    python3 - "$leaked" "$SECRETS/scan-token" <<'PY'
import sys
path, token_file = sys.argv[1:]
token = open(token_file).read().strip()
data = open(path, encoding="utf-8", errors="replace").read()
open(path, "w", encoding="utf-8").write(data.replace(token, "[scan-token]"))
PY
    echo "Redacted the scan token in $leaked" | tee -a "$OUT/meta/redactions.txt"
  done
fi

python3 scripts/dast/summarize.py "$OUT"

if [ ${#failures[@]} -gt 0 ]; then
  echo "DAST run incomplete or checks failed: ${failures[*]}" | tee "$OUT/meta/failures.txt"
  exit 1
fi
echo "DAST run complete: see $OUT/summary.md"
