#!/usr/bin/env bash
# End-to-end smoke test of every endpoint using curl.
#   ./api-tests/smoke.sh                       # against http://localhost:8000
#   BASE_URL=http://host:port ./api-tests/smoke.sh
#   CLEANUP=1 ./api-tests/smoke.sh             # roll back the batches it creates
set -uo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
DIR="$(cd "$(dirname "$0")/.." && pwd)"
S="$DIR/samples"
PASS=0; FAIL=0

json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }

check() { # name expected_status actual_status
  if [ "$2" = "$3" ]; then PASS=$((PASS+1)); printf "  \033[32m✔\033[0m %-48s %s\n" "$1" "$3"
  else FAIL=$((FAIL+1)); printf "  \033[31m✘\033[0m %-48s got %s, expected %s\n" "$1" "$3" "$2"; fi
}

call() { # method path [curl args...] -> sets CODE and BODY
  local m="$1" p="$2"; shift 2
  local out; out=$(curl -s -w $'\n%{http_code}' -X "$m" "$BASE_URL$p" "$@")
  CODE="${out##*$'\n'}"; BODY="${out%$'\n'*}"
}

echo "Target: $BASE_URL"
echo "== Setup"
call GET /health; check "GET /health" 200 "$CODE"
echo "     upstream_reachable=$(echo "$BODY" | json 'd["upstream_reachable"]')"
call POST /dev/seed; check "POST /dev/seed (demo data)" 200 "$CODE"
PARTIAL=$(echo "$BODY" | json 'd["partially_failed"]["batch_id"]')
COMPLETED=$(echo "$BODY" | json 'd["completed"]["batch_id"]')

echo "== Validate"
call POST /hospitals/bulk/validate -F "file=@$S/hospitals_valid.csv";   check "validate: valid CSV" 200 "$CODE"
echo "     valid=$(echo "$BODY" | json 'd["valid"]') rows=$(echo "$BODY" | json 'd["total_rows"]')"
call POST /hospitals/bulk/validate -F "file=@$S/hospitals_invalid.csv"; check "validate: row errors" 200 "$CODE"
echo "     errors=$(echo "$BODY" | json 'len(d["errors"])') warnings=$(echo "$BODY" | json 'len(d["warnings"])')"
call POST /hospitals/bulk/validate -F "file=@$S/hospitals_missing_column.csv"; check "validate: missing column" 200 "$CODE"
call POST /hospitals/bulk/validate -F "file=@$DIR/README.md";            check "validate: wrong file type -> 415" 415 "$CODE"

echo "== Bulk create"
call POST /hospitals/bulk -F "file=@$S/hospitals_demo_network.csv";  check "bulk (sync)" 200 "$CODE"
SYNC=$(echo "$BODY" | json 'd["batch_id"]')
echo "     $(echo "$BODY" | json '"%s/%s created, activated=%s, %ss" % (d["processed_hospitals"], d["total_hospitals"], d["batch_activated"], d["processing_time_seconds"])')"
call POST "/hospitals/bulk?async=true" -F "file=@$S/hospitals_20.csv"; check "bulk (async) -> 202" 202 "$CODE"
ASYNC=$(echo "$BODY" | json 'd["batch_id"]')
call POST /hospitals/bulk -F "file=@$S/hospitals_invalid.csv";        check "bulk: invalid CSV -> 422" 422 "$CODE"
call POST /hospitals/bulk -F "file=@$S/hospitals_too_many.csv";       check "bulk: >20 rows -> 422" 422 "$CODE"

echo "== Track (polling async batch)"
for _ in $(seq 1 120); do
  call GET "/hospitals/bulk/$ASYNC"
  ST=$(echo "$BODY" | json 'd["status"]'); PCT=$(echo "$BODY" | json 'd["progress"]["percent"]')
  printf "\r     status=%-16s progress=%5s%%" "$ST" "$PCT"
  case "$ST" in completed|partially_failed|failed) break;; esac
  sleep 1
done; echo
check "async batch completed" completed "$ST"
call GET /hospitals/bulk;                     check "GET /hospitals/bulk (list)" 200 "$CODE"
echo "     jobs=$(echo "$BODY" | json 'len(d)')"
call GET "/hospitals/bulk/$SYNC/upstream";    check "GET .../upstream" 200 "$CODE"
echo "     upstream active=$(echo "$BODY" | json 'sum(1 for h in d if h["active"])')/$(echo "$BODY" | json 'len(d)')"
call GET "/hospitals/directory?search=demo&limit=5"; check "GET /hospitals/directory?search=demo" 200 "$CODE"
call GET /hospitals/bulk/does-not-exist;      check "unknown batch -> 404" 404 "$CODE"

echo "== Resume & rollback"
call POST "/hospitals/bulk/$PARTIAL/resume";  check "resume partially_failed demo batch" 200 "$CODE"
echo "     status=$(echo "$BODY" | json 'd["status"]') activated=$(echo "$BODY" | json 'd["batch_activated"]')"
call POST "/hospitals/bulk/$PARTIAL/resume";  check "resume again -> 409" 409 "$CODE"
call DELETE "/hospitals/bulk/$SYNC";          check "rollback sync batch" 200 "$CODE"
call DELETE "/hospitals/bulk/$SYNC";          check "rollback again -> 409" 409 "$CODE"

if [ "${CLEANUP:-0}" = "1" ]; then
  echo "== Cleanup"
  for b in "$ASYNC" "$PARTIAL" "$COMPLETED"; do call DELETE "/hospitals/bulk/$b"; check "rollback $b" 200 "$CODE"; done
fi

echo; echo "Passed: $PASS  Failed: $FAIL"
[ "$FAIL" -eq 0 ]
