#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

bash "${DIR}/../validate_plugin.sh"
echo ""
python3 -B -W error "${DIR}/test_ate_kit_cli.py" -v
echo ""
bash "${DIR}/test_preflight.sh"
echo ""
bash "${DIR}/test_validate.sh"
echo ""
bash "${DIR}/test_triage.sh"
echo ""
echo "All agent-substrate-kit checks and unit tests PASSED."
