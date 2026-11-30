#!/usr/bin/env bash
# Phase 4 — reproducible secrets scan via pinned gitleaks container image.
# A direct invocation via sh must reach Bash before using NUL-delimited reads.
if [ -z "${BASH_VERSION:-}" ]; then
  exec bash "$0" "$@"
fi
set -uo pipefail

echo "== Quality Gate — Security audit (gitleaks) =="

ROOT_DIR="$(CDPATH='' cd -P -- "$(dirname -- "$0")/../.." && pwd)" || exit 2
RAW_DIR="$ROOT_DIR/audit/raw"
REPORT="$RAW_DIR/backend-gitleaks.json"
EXIT_SIDE="$REPORT.exitcode"
# v8.30.1 supports the global [[allowlists]] in .gitleaks.toml.
GITLEAKS_IMAGE="${GITLEAKS_IMAGE:-zricethezav/gitleaks@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f}"

mkdir -p "$RAW_DIR" || exit 2
rm -f "$REPORT" "$EXIT_SIDE" || exit 2

scan_error() {
  printf '%s\n' "$1" >"$REPORT"
  printf '%s\n' "${2:-2}" >"$EXIT_SIDE"
  printf 'ERROR: %s\n' "$1" >&2
  exit "${2:-2}"
}

command -v docker >/dev/null 2>&1 || scan_error "gitleaks no ejecutado: docker no disponible."
command -v git >/dev/null 2>&1 || scan_error "gitleaks no ejecutado: git no disponible."

SCAN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/gitleaks-wt.XXXXXX")" \
  || scan_error "No se pudo crear el directorio temporal de gitleaks."
trap 'rm -rf -- "$SCAN_DIR"' EXIT

# Copy tracked regular files from the working tree, including unstaged edits.
# Skip deleted paths and symlinks, and reject parents that resolve outside the repository.
if ! git -C "$ROOT_DIR" ls-files --cached --deduplicate -z | while IFS= read -r -d '' rel; do
  src="$ROOT_DIR/$rel"
  [[ -f "$src" && ! -L "$src" ]] || continue
  parent="$(CDPATH='' cd -P -- "${src%/*}" && printf '%s/' "$PWD")" || exit 2
  case "$parent" in
    "$ROOT_DIR"/*) ;;
    *) continue ;;
  esac
  dest="$SCAN_DIR/$rel"
  mkdir -p -- "${dest%/*}" && cp -- "$src" "$dest" || exit 2
done; then
  scan_error "No se pudo preparar el árbol rastreado para gitleaks."
fi
[ -f "$SCAN_DIR/.gitleaks.toml" ] || scan_error "Falta .gitleaks.toml en el árbol rastreado."

# Use a dedicated findings code to distinguish findings from tool failures.
docker run --rm \
  -v "$SCAN_DIR:/repo:ro" \
  -v "$RAW_DIR:/out" \
  "$GITLEAKS_IMAGE" \
  detect \
  --source=/repo \
  --config=/repo/.gitleaks.toml \
  --redact \
  --no-git \
  --report-format=json \
  --report-path=/out/backend-gitleaks.json \
  --exit-code=3
RC=$?

case "$RC" in
  0)
    if [ ! -s "$REPORT" ]; then
      echo '[]' >"$REPORT" || exit 2
    fi
    ;;
  3)
    [ -s "$REPORT" ] || scan_error "Gitleaks informó hallazgos sin generar el reporte."
    RC=1
    ;;
  1)
    scan_error "Gitleaks falló durante la ejecución (exit 1)."
    ;;
  *)
    scan_error "Gitleaks falló durante la ejecución (exit $RC)." "$RC"
    ;;
esac

# Keep the collector contract: findings are signaled through the report and sidecar.
printf '%s\n' "$RC" >"$EXIT_SIDE" || exit 2
echo "Gitleaks exit=$RC image=$GITLEAKS_IMAGE report=$REPORT mode=git-ls-files-working-tree"
