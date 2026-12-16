#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TRIAGE="${ROOT}/scripts/ate_triage.sh"
STUB="${ROOT}/scripts/tests/stub_kubectl"
PASS=0
FAIL=0

echo "Running test_triage.sh..."

# Case 1 (H3): CRASHED actor with alphabetically-sorted snapshots[] before status.state (rc=0)
RC1=0
OUT1="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_crashed" bash "${TRIAGE}" --actor dev-carol --atespace day2-lab)" || RC1=$?
if [ "${RC1}" -eq 0 ] \
  && grep -q 'kubectl ate revert actor dev-carol -a day2-lab' <<<"${OUT1}" \
  && grep -q 'No EgressPolicy attached' <<<"${OUT1}" \
  && grep -q 'jsonPayload."ate.actor.name"="dev-carol"' <<<"${OUT1}"; then
  echo "  [PASS] H3: CRASHED actor (sorted snapshots[] before state) + revert hint + GKE filter (rc=0)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 1 output missing expected diagnostics (rc=${RC1})" >&2
  printf '%s\n' "${OUT1}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 2 (M5): Typo in actor name reports NOT FOUND, no bogus EgressPolicy warning, and exits 1
RC2=0
OUT2="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_typo" bash "${TRIAGE}" --actor dev-carl --atespace day2-lab)" || RC2=$?
if [ "${RC2}" -eq 1 ] \
  && grep -q '\[NOT FOUND\] Actor `day2-lab/dev-carl` does not exist' <<<"${OUT2}" \
  && ! grep -q 'No EgressPolicy attached' <<<"${OUT2}"; then
  echo "  [PASS] M5: Typo in actor name reports NOT FOUND without bogus EgressPolicy warning (rc=1)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 2 output unexpected for missing actor (rc=${RC2})" >&2
  printf '%s\n' "${OUT2}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 3 (H3): RUNNING actor (sorted snapshots[] before state) on EKS with --token-file (rc=0)
RC3=0
OUT3="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="eks_healthy" bash "${TRIAGE}" --actor dev-alice --atespace day2-lab --token-file /tmp/fake.token)" || RC3=$?
if [ "${RC3}" -eq 0 ] \
  && grep -q 'Provider: `eks`' <<<"${OUT3}" \
  && grep -q 'Actor restored on warm-gvisor-worker-0' <<<"${OUT3}" \
  && grep -q 'spec.nodeName=ip-10-0-1-10' <<<"${OUT3}"; then
  echo "  [PASS] H3: RUNNING actor (sorted snapshots[] before state) on EKS + logs + node hint (rc=0)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 3 output missing expected EKS/node-targeted diagnostics (rc=${RC3})" >&2
  printf '%s\n' "${OUT3}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 4 (M3): CRASHED actor whose status error text contains "not found" (rc=0) must NOT report [NOT FOUND]
RC4=0
OUT4="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_crashmsg" bash "${TRIAGE}" --actor dev-dave --atespace day2-lab)" || RC4=$?
if [ "${RC4}" -eq 0 ] \
  && grep -q 'kubectl ate revert actor dev-dave -a day2-lab' <<<"${OUT4}" \
  && ! grep -q '\[NOT FOUND\]' <<<"${OUT4}"; then
  echo "  [PASS] M3: CRASHED actor with 'not found' in error text emits revert hint (not [NOT FOUND]) (rc=0)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 4 misclassified existing crashed actor (rc=${RC4})" >&2
  printf '%s\n' "${OUT4}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 5 (M3/M5): RBAC Forbidden reported cleanly and exits 1
RC5=0
OUT5="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="rbac_forbidden" bash "${TRIAGE}" --actor dev-alice --atespace day2-lab)" || RC5=$?
if [ "${RC5}" -eq 1 ] \
  && grep -q '\[FORBIDDEN\]' <<<"${OUT5}" \
  && ! grep -q 'All pods in `ate-system` are Ready/Completed' <<<"${OUT5}" \
  && ! grep -q '\[NOT FOUND\]' <<<"${OUT5}"; then
  echo "  [PASS] M3/M5: RBAC Forbidden reported cleanly without bogus healthy/NOT FOUND claims (rc=1)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 5 mishandled RBAC Forbidden (rc=${RC5})" >&2
  printf '%s\n' "${OUT5}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 6 (M3/M5): Unreachable API server reported cleanly and exits 1
RC6=0
OUT6="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_unreachable" bash "${TRIAGE}" --actor dev-alice --atespace day2-lab)" || RC6=$?
if [ "${RC6}" -eq 1 ] \
  && grep -q '\[UNREACHABLE\]' <<<"${OUT6}" \
  && ! grep -q 'All pods in `ate-system` are Ready/Completed' <<<"${OUT6}" \
  && ! grep -q '\[NOT FOUND\]' <<<"${OUT6}"; then
  echo "  [PASS] M3/M5: Unreachable API server reported cleanly without bogus healthy/NOT FOUND claims (rc=1)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 6 mishandled unreachable cluster (rc=${RC6})" >&2
  printf '%s\n' "${OUT6}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 7 (M5): Unauthenticated expired token reports [AUTH ERROR] (NOT [NOT FOUND]) and exits 1
RC7=0
OUT7="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_unauth" bash "${TRIAGE}" --actor dev-alice --atespace day2-lab --token-file /tmp/t)" || RC7=$?
if [ "${RC7}" -eq 1 ] && grep -q '\[AUTH ERROR\]' <<<"${OUT7}" && ! grep -q '\[NOT FOUND\]' <<<"${OUT7}"; then
  echo "  [PASS] M5: Unauthenticated expired token reports [AUTH ERROR] (not [NOT FOUND]) (rc=1)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 7 mishandled Unauthenticated (rc=${RC7})" >&2
  printf '%s\n' "${OUT7}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 8 (M5): DeadlineExceeded and no-ready-api-pods report [UNREACHABLE] (NOT [NOT FOUND]) and exit 1
RC8A=0
OUT8A="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_deadline" bash "${TRIAGE}" --actor dev-alice --atespace day2-lab)" || RC8A=$?
RC8B=0
OUT8B="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_no_api_pods" bash "${TRIAGE}" --actor dev-alice --atespace day2-lab)" || RC8B=$?
if [ "${RC8A}" -eq 1 ] && grep -q '\[UNREACHABLE\]' <<<"${OUT8A}" && ! grep -q '\[NOT FOUND\]' <<<"${OUT8A}" \
  && [ "${RC8B}" -eq 1 ] && grep -q '\[UNREACHABLE\]' <<<"${OUT8B}" && ! grep -q '\[NOT FOUND\]' <<<"${OUT8B}"; then
  echo "  [PASS] M5: DeadlineExceeded and no-ready-api-pods report [UNREACHABLE] (not [NOT FOUND]) (rc=1)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 8 mishandled DeadlineExceeded/outage (rc=${RC8A}/${RC8B})" >&2
  FAIL=$((FAIL + 1))
fi

# Case 9 (L5): Missing argument value prints error message on stderr and exits 2
RC9=0
OUT9="$(bash "${TRIAGE}" --actor 2>&1)" || RC9=$?
if [ "${RC9}" -eq 2 ] && grep -qi 'requires a non-empty value' <<<"${OUT9}"; then
  echo "  [PASS] L5: --actor with missing value prints clear error and exits 2"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 9 expected rc=2 with error message, got rc=${RC9}: ${OUT9}" >&2
  FAIL=$((FAIL + 1))
fi

# Case 10 (F11): client-go stderr warning & Terminated pod in ate-system do NOT show up as unhealthy pods
RC10=0
OUT10="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="triage_pods_clientgo_warn" bash "${TRIAGE}" --actor dev-alice --atespace day2-lab)" || RC10=$?
if [ "${RC10}" -eq 0 ] \
  && grep -q 'All active pods in `ate-system` are Ready/Completed' <<<"${OUT10}" \
  && ! grep -q 'Unhealthy or not-Ready pods' <<<"${OUT10}" \
  && ! grep -q 'client-go deprecation warning' <<<"${OUT10}" \
  && ! grep -q 'no --token-file given' <<<"${OUT10}"; then
  echo "  [PASS] F11/L7: client-go stderr, Terminated pods, and egress token-file warning filtered cleanly (rc=0)"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Case 10 failed stderr/Terminated filtering (rc=${RC10})" >&2
  printf '%s\n' "${OUT10}" >&2
  FAIL=$((FAIL + 1))
fi

echo "test_triage.sh: ${PASS} passed, ${FAIL} failed."
[ "${FAIL}" -eq 0 ]
