#!/usr/bin/env bash
# SoundWave local security checks. Reports go to security-reports/.
# Usage: scripts/security-scan.sh [--image REF] [--report-only] [--no-image] [--strict]
#   --image REF     Inspect locally or pull (default ghcr.io/aiulian25/soundwave:main).
#   --no-image      Explicitly omit Docker and all image checks.
#   --strict        Include unfixed HIGH and CRITICAL issues in Trivy gates.
#   --report-only   Show outcomes without a gate verdict. Scan results return 0.
# Required: Gitleaks, Trivy filesystem and, unless opted out, Trivy image.
# Advisory: hadolint, Trivy config, extra report exports, pip-audit, Syft, Grype.
# Exit 0 for clean required checks, 1 for findings, 2 for incomplete checks or usage.
set -uo pipefail

IMAGE_REF="ghcr.io/aiulian25/soundwave:main"
REPORT_ONLY=0
SCAN_IMAGE=1
STRICT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --image)
      if [[ -z "${2:-}" || "$2" == -* ]]; then
        echo "--image requires an image reference" >&2
        exit 2
      fi
      IMAGE_REF="$2"; shift 2 ;;
    --report-only) REPORT_ONLY=1; shift ;;
    --no-image)    SCAN_IMAGE=0; shift ;;
    --strict)      STRICT=1; shift ;;
    -h|--help)     sed -n '2,/^set /{ /^#/s/^# \{0,1\}//p; }' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 2
cd "${SCRIPT_DIR}/.." || exit 2
OUT_DIR="$PWD/security-reports"
mkdir -p "$OUT_DIR" || exit 2

# Both required tools support a dedicated findings code. Ordinary errors can be 1.
FINDINGS_EXIT=10
TRIVY_GATE_FLAGS=(--severity CRITICAL,HIGH --exit-code "$FINDINGS_EXIT")
if (( ! STRICT )); then
  TRIVY_GATE_FLAGS+=(--ignore-unfixed)
fi
TRIVY_SKIP_DIRS=".venv,venv,frontend/node_modules,node_modules,frontend/dist,staticfiles,backend/staticfiles,audio,cache,data,es,redis,security-reports,.git"
TRIVY_FS_FLAGS=(--skip-dirs "${TRIVY_SKIP_DIRS}")

clean=0
findings=0
missing=0
errors=0
have() { command -v "$1" >/dev/null 2>&1; }

record() {
  printf 'Required %s: %s%s\n' "$1" "$2" "${3:-}"
  case "$2" in
    clean)    ((++clean)) ;;
    findings) ((++findings)) ;;
    missing)  ((++missing)) ;;
    error)    ((++errors)) ;;
  esac
}

required() {
  local name="$1" code
  shift
  if ! have "$1"; then
    record "$name" missing
  elif "$@"; then
    record "$name" clean
  else
    code=$?
    if (( code == FINDINGS_EXIT )); then
      record "$name" findings
    else
      record "$name" error " (exit $code)"
    fi
  fi
}

# Advisory commands have different exit conventions. Never infer a clean scan.
advisory() {
  local name="$1" output="$2" code
  shift 2
  if ! have "$1"; then
    printf 'Advisory %s: missing\n' "$name"
    return
  fi
  if [[ "$output" == - ]]; then
    "$@"
  else
    "$@" > "$OUT_DIR/$output"
  fi
  code=$?
  if (( code == 0 )); then
    printf 'Advisory %s: finished\n' "$name"
  else
    printf 'Advisory %s: findings or error (exit %s)\n' "$name" "$code"
  fi
}

advisory hadolint hadolint.txt hadolint Dockerfile

CFG=()
[[ -f .gitleaks.toml ]] && CFG=(--config .gitleaks.toml)
required gitleaks gitleaks detect --no-banner --redact "${CFG[@]}" \
  --exit-code "$FINDINGS_EXIT" --report-format json --report-path "$OUT_DIR/gitleaks.json"

advisory 'trivy config JSON' - trivy config --quiet -f json -o "$OUT_DIR/trivy-config.json" .
advisory 'trivy config' - trivy config --quiet --severity HIGH,CRITICAL .
advisory 'trivy fs JSON' - trivy fs --quiet --scanners vuln,secret "${TRIVY_FS_FLAGS[@]}" \
  -f json -o "$OUT_DIR/trivy-fs.json" .
required 'trivy fs' trivy fs --quiet --scanners vuln "${TRIVY_FS_FLAGS[@]}" "${TRIVY_GATE_FLAGS[@]}" .

# Prefer the installed module if a pip-audit launcher is broken.
PIP_AUDIT=(pip-audit)
if have python3 && python3 -c 'import pip_audit' 2>/dev/null; then
  PIP_AUDIT=(python3 -m pip_audit)
fi
advisory 'pip-audit JSON' pip-audit.json "${PIP_AUDIT[@]}" -r backend/requirements.txt -f json
advisory pip-audit - "${PIP_AUDIT[@]}" -r backend/requirements.txt
advisory 'syft source' - syft scan "dir:$PWD" -o "cyclonedx-json=$OUT_DIR/sbom.source.cdx.json" -q

if (( ! SCAN_IMAGE )); then
  echo 'Image checks omitted by --no-image'
elif ! have docker; then
  record 'trivy image' missing ' (Docker unavailable)'
elif docker image inspect "$IMAGE_REF" >/dev/null 2>&1 || docker pull "$IMAGE_REF" >/dev/null 2>&1; then
  advisory 'trivy image JSON' - trivy image --quiet --scanners vuln,secret,misconfig \
    -f json -o "$OUT_DIR/trivy-image.json" "$IMAGE_REF"
  required 'trivy image' trivy image --quiet --scanners vuln "${TRIVY_GATE_FLAGS[@]}" "$IMAGE_REF"
  advisory grype grype-image.json grype "$IMAGE_REF" -o json
  advisory 'syft image' - syft scan "docker:$IMAGE_REF" -o "cyclonedx-json=$OUT_DIR/sbom.image.cdx.json" -q
else
  record 'trivy image' error ' (image unavailable)'
fi

printf 'Required checks: clean=%d findings=%d missing=%d errors=%d\n' "$clean" "$findings" "$missing" "$errors"
printf 'Report directory: %s\n' "$OUT_DIR"
if (( REPORT_ONLY )); then
  echo 'REPORT ONLY: no gate verdict'
  exit 0
elif (( missing || errors )); then
  echo 'Security gate: INCOMPLETE'
  exit 2
elif (( findings )); then
  echo 'Security gate: FAILED'
  exit 1
fi
echo 'Security gate: PASSED'
