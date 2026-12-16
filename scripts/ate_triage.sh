#!/usr/bin/env bash
# Cross-plane Agent Substrate incident triage (Substrate API + Kubernetes control plane + logs).
# Strictly GNU Bash 3.2 compatible. Requires only bash + kubectl (with kubectl-ate); never requires gcloud.
# Separates stdout/stderr without temp files so upstream `Warning: no --token-file given` never pollutes JSON or error classification (F9).

set -euo pipefail

usage() {
  echo "Usage: bash ate_triage.sh --actor <actor-name> --atespace <atespace> [--worker-ns <k8s-ns>] [--token-file <path>]" >&2
}

require_val() {
  local opt="$1"
  if [ "$#" -lt 2 ] || [ -z "$2" ]; then
    echo "[ERROR] Option '${opt}' requires a non-empty value." >&2
    usage
    exit 2
  fi
}

ACTOR=""
ATESPACE=""
WORKER_NS=""
TOKEN_FILE=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --actor|-n) require_val "$1" "${2:-}"; ACTOR="$2"; shift 2 ;;
    --atespace|-a) require_val "$1" "${2:-}"; ATESPACE="$2"; shift 2 ;;
    --worker-ns) require_val "$1" "${2:-}"; WORKER_NS="$2"; shift 2 ;;
    --token-file) require_val "$1" "${2:-}"; TOKEN_FILE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[ERROR] Unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

if [ -z "${ACTOR}" ] || [ -z "${ATESPACE}" ]; then
  echo "[ERROR] Both --actor and --atespace are required." >&2
  usage
  exit 2
fi

KUBECTL="${KUBECTL_BIN:-kubectl}"
declare -a ATE_ARGS=()
if [ -n "${TOKEN_FILE}" ]; then
  ATE_ARGS=("--token-file" "${TOKEN_FILE}")
fi

# Zero-temp-file Bash 3.2-safe stdout/stderr capture helper (preserves exact exit code via pipefail).
run_cap() {
  _OUT=""; _ERR=""; _RC=0
  local _tag="__ATE_STDERR_$$__"
  local _raw=""
  _raw="$({ "$@" 2>&1 1>&3 | sed "s/^/${_tag}/"; } 3>&1)" || _RC=$?
  _OUT="$(awk -v t="${_tag}" '{ p = index($0, t); if (p == 0) print; else if (p > 1) print substr($0, 1, p - 1) }' <<<"${_raw}")"
  _ERR="$(awk -v t="${_tag}" '{ p = index($0, t); if (p > 0) print substr($0, p + length(t)) }' <<<"${_raw}")"
}

run_cap "${KUBECTL}" get nodes -o jsonpath='{.items[0].spec.providerID}'
if [ "${_RC}" -ne 0 ]; then
  PROVIDER="unknown"
else
  PROVIDER="generic"
  case "${_OUT}" in
    gce://*) PROVIDER="gke" ;;
    kind://*) PROVIDER="kind" ;;
    aws://*) PROVIDER="eks" ;;
    azure://*) PROVIDER="aks" ;;
  esac
fi
CTX="$("${KUBECTL}" config current-context 2>/dev/null || echo "unknown")"

echo "# Agent Substrate Cross-Plane Triage: ${ATESPACE}/${ACTOR}"
echo "- Context: \`${CTX}\` | Provider: \`${PROVIDER}\`"
echo ""

echo "## 1. Actor State (Substrate Control Plane)"
run_cap "${KUBECTL}" ate ${ATE_ARGS[@]+"${ATE_ARGS[@]}"} get actor "${ACTOR}" -a "${ATESPACE}" -o json
ACTOR_RC="${_RC}"
ACTOR_JSON="${_OUT}"
ACTOR_ERR_RAW="${_ERR}"
# Strip the upstream default-identity warning so it never triggers false [AUTH ERROR] (F9).
ACTOR_ERR="$(grep -viE '^Warning:[[:space:]]*no --token-file given' <<<"${ACTOR_ERR_RAW}" || true)"

if [ "${ACTOR_RC}" -eq 0 ]; then
  printf '```json\n%s\n```\n\n' "${ACTOR_JSON}"
else
  COMBINED_ERR="${ACTOR_ERR}"
  [ -n "${ACTOR_JSON}" ] && COMBINED_ERR="${ACTOR_JSON}"$'\n'"${ACTOR_ERR}"
  printf '```text\n%s\n```\n\n' "${COMBINED_ERR}"
fi

# Classify lookup errors strictly: gRPC codes FIRST, then specific transport/token errors; never default outages to [NOT FOUND] (M5, F9).
ACTOR_LOOKUP="ok"
if [ "${ACTOR_RC}" -ne 0 ]; then
  ERR_CHECK="${ACTOR_ERR}"$'\n'"${ACTOR_JSON}"
  if grep -qiE 'code = NotFound|\bNotFound\b' <<<"${ERR_CHECK}" && ! grep -qiE 'services "api" not found' <<<"${ERR_CHECK}"; then
    ACTOR_LOOKUP="not_found"
  elif grep -qiE 'code = PermissionDenied|\bPermissionDenied\b|\bForbidden\b|permission[[:space:]]*denied' <<<"${ERR_CHECK}"; then
    ACTOR_LOOKUP="forbidden"
  elif grep -qiE 'code = Unauthenticated|\bUnauthenticated\b|\bUnauthorized\b|must be logged in' <<<"${ERR_CHECK}"; then
    ACTOR_LOOKUP="auth"
  elif grep -qiE 'code = Unavailable|\bUnavailable\b|code = DeadlineExceeded|\bDeadlineExceeded\b' <<<"${ERR_CHECK}"; then
    ACTOR_LOOKUP="unreachable"
  elif grep -qiE 'reading token file|token.*expired|invalid.*token' <<<"${ERR_CHECK}"; then
    ACTOR_LOOKUP="auth"
  elif grep -qiE 'no ready api pods|services "api" not found|failed to connect|unable to connect|connection refused|i/o timeout|no such host|dial tcp|deadline exceeded|x509:' <<<"${ERR_CHECK}"; then
    ACTOR_LOOKUP="unreachable"
  elif grep -qiE 'actor [^[:space:]]+ not found|atespace [^[:space:]]+ not found' <<<"${ERR_CHECK}" && ! grep -qiE 'services "api" not found|no such file' <<<"${ERR_CHECK}"; then
    ACTOR_LOOKUP="not_found"
  else
    ACTOR_LOOKUP="error"
  fi
fi

ACTOR_STATE=""
WORKER_POD=""
WORKER_NS_DETECTED=""
if [ "${ACTOR_LOOKUP}" = "ok" ]; then
  if command -v jq >/dev/null 2>&1; then
    ACTOR_STATE="$(jq -r '.status.state // empty' <<<"${ACTOR_JSON}" 2>/dev/null || true)"
    WORKER_POD="$(jq -r '.status.workerAssignment.workerPod // empty' <<<"${ACTOR_JSON}" 2>/dev/null || true)"
    WORKER_NS_DETECTED="$(jq -r '.status.workerAssignment.workerNamespace // empty' <<<"${ACTOR_JSON}" 2>/dev/null || true)"
  elif command -v python3 >/dev/null 2>&1 && python3 -c 'pass' >/dev/null 2>&1; then
    PARSED_ACTOR="$(python3 -c 'import json, sys; d = json.load(sys.stdin) or {}; st = d.get("status") or {}; wa = st.get("workerAssignment") or {}; print("|".join(str(x or "") for x in (st.get("state"), wa.get("workerPod"), wa.get("workerNamespace"))))' <<<"${ACTOR_JSON}" 2>/dev/null || echo "||")"
    IFS='|' read -r ACTOR_STATE WORKER_POD WORKER_NS_DETECTED <<<"${PARSED_ACTOR}"
  fi
  if [ -z "${ACTOR_STATE}" ]; then
    ACTOR_STATE="$(grep -oE 'ACTOR_STATE_[A-Z0-9_]+' <<<"${ACTOR_JSON}" | head -n 1 || true)"
  fi
  if [ -z "${WORKER_POD}" ]; then
    WORKER_POD="$(sed -nE 's/.*"workerPod"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/p; s/^[[:space:]]*workerPod:[[:space:]]*([^[:space:]]+).*/\1/p' <<<"${ACTOR_JSON}" | head -n 1 || true)"
  fi
  if [ -z "${WORKER_NS_DETECTED}" ]; then
    WORKER_NS_DETECTED="$(sed -nE 's/.*"workerNamespace"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/p; s/^[[:space:]]*workerNamespace:[[:space:]]*([^[:space:]]+).*/\1/p' <<<"${ACTOR_JSON}" | head -n 1 || true)"
  fi
fi
TARGET_WORKER_NS="${WORKER_NS:-${WORKER_NS_DETECTED}}"

echo "## 2. Egress Policy"
EGRESS_RC=0
EGRESS_OUT=""
if [ "${ACTOR_LOOKUP}" = "ok" ]; then
  run_cap "${KUBECTL}" ate ${ATE_ARGS[@]+"${ATE_ARGS[@]}"} get egress-policy "${ACTOR}" -a "${ATESPACE}" -o yaml
  EGRESS_RC="${_RC}"
  EGRESS_ERR="$(grep -viE '^Warning:[[:space:]]*no --token-file given' <<<"${_ERR}" || true)"
  if [ "${EGRESS_RC}" -eq 0 ]; then
    EGRESS_OUT="${_OUT}"
  else
    EGRESS_OUT="${EGRESS_ERR}"
    [ -n "${_OUT}" ] && EGRESS_OUT="${_OUT}"$'\n'"${EGRESS_ERR}"
  fi
  printf '```yaml\n%s\n```\n\n' "${EGRESS_OUT}"
else
  echo "- Skipped (actor lookup status: \`${ACTOR_LOOKUP}\`)."
  echo ""
fi

echo "## 3. Worker Capacity & Live Utilization"
WORKERS_OUT="$("${KUBECTL}" ate ${ATE_ARGS[@]+"${ATE_ARGS[@]}"} get workers 2>&1 || true)"
TOP_OUT="$("${KUBECTL}" ate ${ATE_ARGS[@]+"${ATE_ARGS[@]}"} top workers 2>&1 || true)"
printf '```text\n%s\n---\n%s\n```\n\n' "${WORKERS_OUT}" "${TOP_OUT}"

echo "## 4. Kubernetes Control-Plane & Worker Pod Health"
run_cap "${KUBECTL}" -n ate-system get pods --no-headers
ATE_POD_RC="${_RC}"
ATE_PODS_OUT="${_OUT}"
ATE_PODS_ERR="${_ERR}"
if [ "${ATE_POD_RC}" -ne 0 ]; then
  echo "- **Could not inspect \`ate-system\` pods** (exit ${ATE_POD_RC}):"
  printf '```text\n%s\n```\n' "${ATE_PODS_ERR:-${ATE_PODS_OUT}}"
elif [ -z "${ATE_PODS_OUT}" ] || grep -qi 'No resources found' <<<"${ATE_PODS_OUT}"; then
  echo "- No pods found in namespace \`ate-system\`."
else
  ATE_BAD="$(awk '
    NF {
      ready = $2
      status = $3
      if (status == "Completed" || status == "Succeeded" || status == "Evicted" || status == "Terminated" || status == "Shutdown" || status == "NodeShutdown") next
      if (status == "Running") {
        n = split(ready, r, "/")
        if (n == 2 && r[1] + 0 == r[2] + 0 && r[2] + 0 > 0) next
      }
      print
    }
  ' <<<"${ATE_PODS_OUT}")"
  if [ -n "${ATE_BAD}" ]; then
    echo "Unhealthy or not-Ready pods in \`ate-system\`:"
    printf '```text\n%s\n```\n' "${ATE_BAD}"
  else
    echo "- All active pods in \`ate-system\` are Ready/Completed."
  fi
fi

WORKER_NODE=""
if [ -n "${WORKER_POD}" ]; then
  if [ -n "${TARGET_WORKER_NS}" ]; then
    WORKER_NODE="$("${KUBECTL}" -n "${TARGET_WORKER_NS}" get pod "${WORKER_POD}" -o jsonpath='{.spec.nodeName}' 2>/dev/null || true)"
    EVENTS_OUT="$("${KUBECTL}" -n "${TARGET_WORKER_NS}" get events --field-selector "involvedObject.name=${WORKER_POD}" --sort-by=.lastTimestamp 2>&1 | tail -n 15 || true)"
  else
    EVENTS_OUT="$("${KUBECTL}" get events -A --field-selector "involvedObject.name=${WORKER_POD}" --sort-by=.lastTimestamp 2>&1 | tail -n 15 || true)"
  fi
  echo "- Assigned Worker Pod: \`${WORKER_POD}\` (namespace: \`${TARGET_WORKER_NS:-default}\`, node: \`${WORKER_NODE:-unknown}\`)"
  printf '```text\n%s\n```\n' "${EVENTS_OUT}"
else
  echo "- No Worker Pod currently assigned (expected when SUSPENDED, CRASHED, or lookup failed)."
fi
echo ""

echo "## 5. Recent Actor Logs"
if [ "${ACTOR_STATE}" = "ACTOR_STATE_RUNNING" ]; then
  LOGS_OUT="$("${KUBECTL}" ate ${ATE_ARGS[@]+"${ATE_ARGS[@]}"} logs actor "${ACTOR}" -a "${ATESPACE}" 2>&1 | tail -n 30 || true)"
  printf '```text\n%s\n```\n\n' "${LOGS_OUT}"
else
  echo "- Skipped live stream (actor state is \`${ACTOR_STATE:-${ACTOR_LOOKUP}}\`; \`kubectl ate logs\` streams only while RUNNING)."
  echo ""
fi

echo "## 6. Automated Hints & Next-Step Queries"
if [ "${ACTOR_LOOKUP}" = "auth" ]; then
  echo "- **[AUTH ERROR] Authentication failed (\`Unauthenticated\` / expired or unreadable \`--token-file\`).** Refresh credentials or verify the \`--token-file\` path before retrying."
elif [ "${ACTOR_LOOKUP}" = "forbidden" ]; then
  echo "- **[FORBIDDEN] Caller lacks RBAC / AccessPolicy permission for \`${ATESPACE}/${ACTOR}\`.** Verify \`--token-file\` and \`kubectl ate get access-policy -a ${ATESPACE}\`."
elif [ "${ACTOR_LOOKUP}" = "unreachable" ]; then
  echo "- **[UNREACHABLE] Could not reach the cluster or \`ate-api-server\` (outage, timeout, TLS error, or missing \`ate-system/api\` service).** Do NOT recreate the actor; run \`ate_preflight.sh\` and inspect \`ate-system\` pods first."
elif [ "${ACTOR_LOOKUP}" = "not_found" ]; then
  echo "- **[NOT FOUND] Actor \`${ATESPACE}/${ACTOR}\` does not exist.** Verify exact spelling and atespace:"
  echo "  \`kubectl ate get actors -A\`"
elif [ "${ACTOR_LOOKUP}" = "error" ]; then
  echo "- **[LOOKUP ERROR] Failed to query actor \`${ATESPACE}/${ACTOR}\` (exit ${ACTOR_RC}).** Inspect Section 1 output before taking mutating actions."
else
  if [ "${ACTOR_STATE}" = "ACTOR_STATE_CRASHED" ]; then
    echo "- **[ACTION REQUIRED] Actor is CRASHED:** \`resume\` will be rejected. Run:"
    echo "  \`kubectl ate revert actor ${ACTOR} -a ${ATESPACE}\`"
  fi
  if [ -z "${EGRESS_OUT//[$' \t\r\n']}" ] || grep -qiE 'not[[:space:]]*found|NotFound|has no egress policy|no egress' <<<"${EGRESS_OUT} ${EGRESS_ERR}"; then
    echo "- **[EGRESS WARNING] No EgressPolicy attached:** All outbound traffic is blocked (\`NXDOMAIN\`). Attach a least-privilege policy with \`ate-kit egress allow ${ACTOR} -a ${ATESPACE} --host <hostname>\` or \`kubectl ate create egress-policy ${ACTOR} -a ${ATESPACE} -f policy.yaml\`."
  fi
  echo "- **Trace a wake-up end-to-end:** \`kubectl ate --trace resume actor ${ACTOR} -a ${ATESPACE}\`"
fi

if [ "${PROVIDER}" = "gke" ]; then
  echo "- **GKE Cloud Logging filter (captures both container labels and ateapi/atelet jsonPayload):**"
  echo '  ```text'
  echo "  resource.type=\"k8s_container\""
  echo "  (labels.\"ate.actor.name\"=\"${ACTOR}\" OR jsonPayload.\"ate.actor.name\"=\"${ACTOR}\")"
  echo '  ```'
else
  echo "- **Generic Kubernetes control-plane log inspection:**"
  echo "  \`kubectl -n ate-system logs deploy/ate-api-server --tail=50 | grep ${ACTOR}\`"
  if [ -n "${WORKER_NODE}" ]; then
    echo "  \`ATELET_POD=\$(kubectl -n ate-system get pods -l app=atelet --field-selector spec.nodeName=${WORKER_NODE} -o jsonpath='{.items[0].metadata.name}') && kubectl -n ate-system logs \${ATELET_POD} --tail=50 | grep ${ACTOR}\`"
  else
    echo "  \`kubectl -n ate-system get pods -o wide | grep atelet\`  # pick the atelet pod on the actor's worker node, then run kubectl -n ate-system logs <atelet-pod>"
  fi
fi

if [ "${ACTOR_LOOKUP}" != "ok" ]; then
  exit 1
fi
exit 0
