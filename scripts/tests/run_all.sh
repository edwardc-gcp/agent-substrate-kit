#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

bash "${DIR}/../validate_plugin.sh"
echo ""
bash "${DIR}/test_guard.sh"
echo ""
python3 "${DIR}/test_guard_matrix.py"
echo ""
python3 "${DIR}/test_guard_combinatorial.py"
echo ""
bash "${DIR}/test_preflight.sh"
echo ""
bash "${DIR}/test_validate.sh"
echo ""
bash "${DIR}/test_triage.sh"
echo ""
echo "All agent-substrate-kit checks and unit tests PASSED."
