#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
launcher_python=${SHIPREADY_PYTHON:-${PYTHON:-}}
if [[ -z "$launcher_python" ]]; then
  if command -v python3.12 >/dev/null 2>&1; then
    launcher_python=python3.12
  elif command -v python3 >/dev/null 2>&1; then
    launcher_python=python3
  else
    echo "[shipready] Python 3.12 is required; install it or set SHIPREADY_PYTHON." >&2
    exit 1
  fi
fi
# Public launch defaults to isolated, anonymous synthetic demo. The internal
# Python module keeps its legacy programmatic CLI for existing QA scripts.
personal=false
explicit=false
forward=()
for arg in "$@"; do
  case "$arg" in
    --personal) personal=true ;;
    --demo|--setup-only|--rebuild|-h|--help|--internal-*) explicit=true; forward+=("$arg") ;;
    *) forward+=("$arg") ;;
  esac
done
if [[ "$personal" == false && "$explicit" == false ]]; then forward+=(--demo); fi
exec "$launcher_python" -m scripts.launch "${forward[@]}"
