#!/usr/bin/env bash
# Offline static validator for Agent Substrate (ate.dev/v1) and GKE WorkerPool/ComputeClass manifests.
# Supports both YAML (.yaml/.yml/.tmpl) and JSON (.json) via scripts/ate_validate.py (Python 3 stdlib only).
# Compatible with GNU Bash 3.2+ and Python 3.8+.

set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: bash ate_validate.sh <file-or-dir> [...]" >&2
  exit 2
fi

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'pass' >/dev/null 2>&1; then
  echo "[ERROR] A working python3 interpreter is required to run ate_validate.sh" >&2
  exit 2
fi

_SELF="${BASH_SOURCE[0]}"
case "${_SELF}" in
  */*) SCRIPT_DIR="$(cd "${_SELF%/*}" && pwd)" ;;
  *)   SCRIPT_DIR="$(pwd)" ;;
esac

exec python3 "${SCRIPT_DIR}/ate_validate.py" "$@"
