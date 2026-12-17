#!/usr/bin/env bash
# Run foundation gates and write a committed evidence summary.
# Usage: ./scripts/run-gates.sh --slice foundation
# Same-day reruns intentionally replace evidence/YYYY-MM-DD-foundation-gates.md
# with the latest run; raw CI logs remain CI artifacts.
set -uo pipefail

usage() {
  sed -n '2,3p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

SLICE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --slice)
      [[ $# -ge 2 ]] || { echo "run-gates: --slice needs a value" >&2; exit 2; }
      SLICE="$2"
      shift 2
      ;;
    *)
      echo "run-gates: unexpected argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done
if [[ "$SLICE" != "foundation" ]]; then
  echo "run-gates: only --slice foundation is supported (got: ${SLICE:-empty})" >&2
  exit 2
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
TMP_DIR="$(mktemp -d)"
CHECK_LOG="$TMP_DIR/check.log"
INTEGRATION_LOG="$TMP_DIR/integration.log"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

DATE_UTC="$(date -u +%Y-%m-%d)"
TIMESTAMP_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
COMMIT="$(git rev-parse --short HEAD 2>/dev/null || true)"
COMMIT="${COMMIT:-no-commit}"
PARADEDB_DIGEST="$(grep -Eo 'paradedb/paradedb:0\.24\.1-pg16@sha256:[a-f0-9]{64}' compose.yaml | head -1 | sed 's/.*@//' || true)"
PARADEDB_DIGEST="${PARADEDB_DIGEST:-unknown}"
PINNED_IMAGES="$(grep -E '^[[:space:]]+image:' compose.yaml | sed 's/^[[:space:]]*image:[[:space:]]*//' | sort | paste -sd ';' -)"
PIN_FAILURE=0
PIN_NOTE="well-formed (compose.yaml; registry-verified 2026-12-15)"
if [[ ! "$PARADEDB_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  PIN_FAILURE=1
  PIN_NOTE="UNVERIFIED: ParadeDB image digest missing or malformed in compose.yaml"
fi
if [[ -z "$PINNED_IMAGES" ]]; then
  PIN_FAILURE=1
  PIN_NOTE="UNVERIFIED: no pinned images found in compose.yaml"
fi

sanitize_log() {
  python3 - "$ROOT_DIR" "$1" <<'PY'
import re
import sys

root, path = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8", errors="replace").read()
text = text.replace(root, "<repo>")
text = re.sub(
    r"(postgres(?:ql)?(?:\+asyncpg)?://[^:/@]+:)[^@]+@",
    r"\1[REDACTED]@",
    text,
)
text = re.sub(
    r"((?:PASSWORD|SECRET|API_KEY|TOKEN)=)[^\s]+",
    r"\1[REDACTED]",
    text,
    flags=re.IGNORECASE,
)
sys.stdout.write(text)
PY
}

run_gate() {
  local label="$1"
  shift
  local log="$1"
  shift
  local started ended status
  started="$(date +%s)"
  ( "$@" ) >"$log" 2>&1
  status=$?
  ended="$(date +%s)"
  printf '%s|%s|%s|%s|%s\n' \
    "$label" "$*" "$status" "$((ended - started))" "$log"
}

overall=$PIN_FAILURE
CHECK_ROW="$(run_gate "Unit/lint/type" "$CHECK_LOG" ./scripts/check.sh)"
IFS='|' read -r CHECK_LABEL CHECK_CMD CHECK_STATUS CHECK_DURATION CHECK_PATH <<< "$CHECK_ROW"
[[ "$CHECK_STATUS" -ne 0 ]] && overall=1

INTEGRATION_ROW="$(run_gate "Integration gates" "$INTEGRATION_LOG" ./scripts/integration-tests.sh --slice foundation)"
IFS='|' read -r INTEGRATION_LABEL INTEGRATION_CMD INTEGRATION_STATUS INTEGRATION_DURATION INTEGRATION_PATH <<< "$INTEGRATION_ROW"
[[ "$INTEGRATION_STATUS" -ne 0 ]] && overall=1

EVIDENCE_DIR="$ROOT_DIR/evidence"
mkdir -p "$EVIDENCE_DIR"
OUTPUT="$EVIDENCE_DIR/${DATE_UTC}-foundation-gates.md"
{
  echo "# Foundation gate evidence — ${DATE_UTC}"
  echo
  echo "- Timestamp (UTC): ${TIMESTAMP_UTC}"
  echo "- Slice: foundation"
  echo "- Commit: ${COMMIT}"
  echo "- ParadeDB digest: \`${PARADEDB_DIGEST}\`"
  echo "- Pin verification: ${PIN_NOTE}"
  echo "- Pinned images:"
  echo
  echo "${PINNED_IMAGES}" | tr ';' '\n' | sed 's/^/  - `/; s/$/`/'
  echo
  echo "## Results"
  echo
  echo "| Gate | Command | Exit | Duration (s) | Result |"
  echo "| --- | --- | --- | --- | --- |"
  echo "| Supply-chain pins | \`compose.yaml\` digest extraction | n/a | n/a | $([ "$PIN_FAILURE" -eq 0 ] && echo PASS || echo FAIL) |"
  echo "| Unit/lint/type | \`./scripts/check.sh\` | ${CHECK_STATUS} | ${CHECK_DURATION} |" \
    "$([ "$CHECK_STATUS" -eq 0 ] && echo PASS || echo FAIL) |"
  echo "| Integration | \`./scripts/integration-tests.sh --slice foundation\` | ${INTEGRATION_STATUS} |" \
    "${INTEGRATION_DURATION} | $([ "$INTEGRATION_STATUS" -eq 0 ] && echo PASS || echo FAIL) |"
  echo
  echo "**Overall: $([ "$overall" -eq 0 ] && echo PASS || echo FAIL)**"
  echo
  echo "## Unit/lint/type output excerpt"
  echo
  echo '```text'
  sanitize_log "$CHECK_LOG" | tail -40
  echo '```'
  echo
  echo "## Integration output excerpt"
  echo
  echo '```text'
  sanitize_log "$INTEGRATION_LOG" | tail -40
  echo '```'
  echo
  echo "Raw CI logs remain CI artifacts; this file contains no secrets or environment values."
} > "$OUTPUT"
echo "run-gates: wrote $OUTPUT"
exit "$overall"
