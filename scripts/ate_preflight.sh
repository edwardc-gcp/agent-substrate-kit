#!/usr/bin/env bash
# Cloud-agnostic Agent Substrate environment and cluster preflight check.
# Strictly GNU Bash 3.2 compatible. Requires only bash + kubectl; never requires gcloud or temp files (F21).
# Separates stdout/stderr cleanly (client-go warnings never corrupt provider detection, F18),
# tolerates stale Evicted/Terminated/Shutdown pods and partial aggregated-API discovery, and enforces GKE >= 1.37 on ALL node pools.

set -euo pipefail

KUBECTL="${KUBECTL_BIN:-kubectl}"
FAILURES=0
WARNINGS=0

declare -a KCTL_TIMEOUT=()
if [ -n "${KUBECTL_REQUEST_TIMEOUT:-}" ]; then
  KCTL_TIMEOUT=("--request-timeout=${KUBECTL_REQUEST_TIMEOUT}")
elif [ -z "${KUBECTL_BIN:-}" ]; then
  KCTL_TIMEOUT=("--request-timeout=10s")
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

declare -a ROWS=()

add_row() {
  local check="$1"
  local status="$2"
  local detail="$3"
  detail="$(printf '%s' "${detail}" | tr '\r\n' '  ' | sed 's/  */ /g; s/^ //; s/ $//')"
  ROWS+=("| ${check} | ${status} | ${detail} |")
  if [ "${status}" = "FAIL" ]; then
    FAILURES=$((FAILURES + 1))
  elif [ "${status}" = "WARN" ]; then
    WARNINGS=$((WARNINGS + 1))
  fi
}

is_forbidden() {
  grep -qiE 'forbidden|cannot list resource|cannot get resource' <<<"$1"
}

is_unauthorized() {
  grep -qiE 'unauthorized|must be logged in|unauthenticated|token.*expired|invalid.*credentials' <<<"$1"
}

# 1. kubectl binary & context
if command -v "${KUBECTL}" >/dev/null 2>&1; then
  CTX="$("${KUBECTL}" config current-context 2>/dev/null || true)"
  if [ -n "${CTX}" ]; then
    add_row "kubectl & context" "PASS" "context=\`${CTX}\`"
  else
    add_row "kubectl & context" "FAIL" "kubectl found, but no current context configured"
  fi
else
  add_row "kubectl & context" "FAIL" "kubectl not found on PATH"
fi

# 2. kubectl-ate plugin
ATE_VER="$("${KUBECTL}" ate --version 2>/dev/null | head -n 1 || true)"
if [ -n "${ATE_VER}" ]; then
  add_row "kubectl-ate plugin" "PASS" "${ATE_VER}"
else
  add_row "kubectl-ate plugin" "FAIL" "kubectl ate not found (install kubectl-ate on PATH)"
fi

# 3. True cluster reachability, auth check & Kubernetes serverVersion check (never fall back to clientVersion)
CLUSTER_REACHABLE=0
AUTH_FAILED=0
run_cap "${KUBECTL}" ${KCTL_TIMEOUT[@]+"${KCTL_TIMEOUT[@]}"} version -o json
SERVER_VER_JSON="${_OUT}"
VER_ERR="${_ERR}"
VER_RC="${_RC}"

K8S_MAJOR=""
K8S_MINOR=""
K8S_GIT=""
if [ -n "${SERVER_VER_JSON}" ]; then
  if command -v jq >/dev/null 2>&1; then
    K8S_MAJOR="$(jq -r '.serverVersion.major // empty' <<<"${SERVER_VER_JSON}" 2>/dev/null || true)"
    K8S_MINOR="$(jq -r '.serverVersion.minor // empty' <<<"${SERVER_VER_JSON}" 2>/dev/null || true)"
    K8S_GIT="$(jq -r '.serverVersion.gitVersion // empty' <<<"${SERVER_VER_JSON}" 2>/dev/null || true)"
  elif command -v python3 >/dev/null 2>&1 && python3 -c 'pass' >/dev/null 2>&1; then
    PARSED_VER="$(python3 -c 'import json, sys; sv = (json.load(sys.stdin) or {}).get("serverVersion") or {}; print("|".join(str(sv.get(k, "")) for k in ("major", "minor", "gitVersion")))' <<<"${SERVER_VER_JSON}" 2>/dev/null || echo "||")"
    IFS='|' read -r K8S_MAJOR K8S_MINOR K8S_GIT <<<"${PARSED_VER}"
  else
    SV_BLOCK="$(tr '\n' ' ' <<<"${SERVER_VER_JSON}" | sed -nE 's/.*"serverVersion"[[:space:]]*:[[:space:]]*\{([^}]*)\}.*/\1/p')"
    if [ -n "${SV_BLOCK}" ]; then
      K8S_GIT="$(sed -nE 's/.*"gitVersion"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/p' <<<"${SV_BLOCK}")"
      K8S_MAJOR="$(sed -nE 's/.*"major"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/p' <<<"${SV_BLOCK}")"
      K8S_MINOR="$(sed -nE 's/.*"minor"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/p' <<<"${SV_BLOCK}")"
    fi
  fi
fi

K8S_MINOR_NUM="$(sed 's/[^0-9].*$//' <<<"${K8S_MINOR}")"
# Fall back to parsing K8S_GIT (e.g. v1.37.1-gke.100) if serverVersion.major/minor are empty (F11)
if { [ -z "${K8S_MAJOR}" ] || [ -z "${K8S_MINOR_NUM}" ]; } && [ -n "${K8S_GIT}" ]; then
  _gv="${K8S_GIT#v}"
  _gmaj="${_gv%%.*}"
  _grest="${_gv#*.}"
  _gmin="${_grest%%[!0-9]*}"
  case "${_gmaj}" in ""|*[!0-9]*) _gmaj="" ;; esac
  case "${_gmin}" in ""|*[!0-9]*) _gmin="" ;; esac
  [ -z "${K8S_MAJOR}" ] && K8S_MAJOR="${_gmaj}"
  [ -z "${K8S_MINOR_NUM}" ] && K8S_MINOR_NUM="${_gmin}"
fi

if [ "${VER_RC}" -eq 0 ] && [ -n "${K8S_MAJOR}" ] && [ -n "${K8S_MINOR_NUM}" ]; then
  CLUSTER_REACHABLE=1
  if [ "${K8S_MAJOR}" -gt 1 ] || [ "${K8S_MINOR_NUM}" -ge 37 ]; then
    add_row "Kubernetes version" "PASS" "${K8S_GIT:-v${K8S_MAJOR}.${K8S_MINOR_NUM}} (>= 1.37 GA PodCertificateRequest & ClusterTrustBundle)"
  elif [ "${K8S_MINOR_NUM}" -eq 36 ]; then
    add_row "Kubernetes version" "WARN" "${K8S_GIT:-v1.36} (1.36 requires beta PodCertificateRequest & ClusterTrustBundle enabled; GKE requires 1.37+)"
  else
    add_row "Kubernetes version" "FAIL" "${K8S_GIT:-v${K8S_MAJOR}.${K8S_MINOR_NUM}} (unsupported; Agent Substrate requires Kubernetes >= 1.36, GKE >= 1.37)"
  fi
elif grep -qiE 'gke-gcloud-auth-plugin|exec: executable .* not found|no Auth Provider found' <<<"${VER_ERR} ${SERVER_VER_JSON}"; then
  AUTH_FAILED=1
  add_row "Kubernetes version" "FAIL" "Missing kubeconfig auth plugin (e.g. gke-gcloud-auth-plugin not installed or not on PATH); install it before connecting"
elif is_unauthorized "${VER_ERR} ${SERVER_VER_JSON}"; then
  AUTH_FAILED=1
  add_row "Kubernetes version" "FAIL" "Authentication failed (Unauthorized / expired credentials); refresh kubeconfig login"
elif [ -n "${K8S_MAJOR}" ] && [ -n "${K8S_MINOR_NUM}" ]; then
  if "${KUBECTL}" ${KCTL_TIMEOUT[@]+"${KCTL_TIMEOUT[@]}"} get --raw=/readyz >/dev/null 2>&1; then
    CLUSTER_REACHABLE=1
    add_row "Kubernetes version" "WARN" "${K8S_GIT:-v${K8S_MAJOR}.${K8S_MINOR_NUM}} (kubectl version exited ${VER_RC}, cluster reachable)"
  else
    add_row "Kubernetes version" "FAIL" "API server unreachable (kubectl version exited ${VER_RC})"
  fi
elif [ "${VER_RC}" -eq 0 ] && grep -q '"serverVersion"' <<<"${SERVER_VER_JSON}"; then
  CLUSTER_REACHABLE=1
  add_row "Kubernetes version" "FAIL" "Cluster responded, but serverVersion major/minor fields are empty or unparseable"
else
  add_row "Kubernetes version" "FAIL" "API server unreachable (no serverVersion returned by kubectl version)"
fi

# 4. Detect provider from node providerID (stdout separated from stderr so client-go warnings never turn GKE into generic, F18)
SKIP_REASON="API server unreachable"
[ "${AUTH_FAILED}" -eq 1 ] && SKIP_REASON="authentication failed"
PROVIDER="unreachable"
[ "${AUTH_FAILED}" -eq 1 ] && PROVIDER="unauthorized"

if [ "${CLUSTER_REACHABLE}" -eq 1 ]; then
  run_cap "${KUBECTL}" ${KCTL_TIMEOUT[@]+"${KCTL_TIMEOUT[@]}"} get nodes -o jsonpath='{.items[0].spec.providerID}'
  PROV_RC="${_RC}"
  PROVIDER_ID="${_OUT}"
  PROV_ERR="${_ERR}"
  if [ "${PROV_RC}" -ne 0 ] && is_unauthorized "${PROV_ERR} ${PROVIDER_ID}"; then
    PROVIDER="unauthorized"
    add_row "Detected provider" "FAIL" "Authentication failed (Unauthorized) when listing nodes"
  elif [ "${PROV_RC}" -ne 0 ] && is_forbidden "${PROV_ERR} ${PROVIDER_ID}"; then
    PROVIDER="unknown-rbac"
    add_row "Detected provider" "WARN" "Insufficient RBAC (Forbidden) to list nodes; provider unknown"
  elif [ "${PROV_RC}" -ne 0 ] && grep -qiE 'index out of bounds|not found' <<<"${PROV_ERR} ${PROVIDER_ID}"; then
    case "${K8S_GIT}" in
      *-gke.*)
        PROVIDER="gke"
        add_row "Detected provider" "INFO" "gke (inferred from serverVersion ${K8S_GIT}; 0 nodes currently registered)"
        ;;
      *-eks.*)
        PROVIDER="eks"
        add_row "Detected provider" "INFO" "eks (inferred from serverVersion ${K8S_GIT}; 0 nodes currently registered)"
        ;;
      *)
        PROVIDER="unknown-empty"
        add_row "Detected provider" "INFO" "0 nodes currently registered in cluster (provider undetermined until nodes scale up)"
        ;;
    esac
  elif [ "${PROV_RC}" -ne 0 ]; then
    PROVIDER="unknown"
    SHORT_ERR="$(printf '%s' "${PROV_ERR:-${PROVIDER_ID}}" | tr '\r\n' ' ' | cut -c1-120)"
    add_row "Detected provider" "WARN" "Could not query nodes (${SHORT_ERR})"
  else
    case "${PROVIDER_ID}" in
      gce://*) PROVIDER="gke" ;;
      kind://*) PROVIDER="kind" ;;
      aws://*) PROVIDER="eks" ;;
      azure://*) PROVIDER="aks" ;;
      "")
        case "${K8S_GIT}" in
          *-gke.*) PROVIDER="gke" ;;
          *-eks.*) PROVIDER="eks" ;;
          *) PROVIDER="generic" ;;
        esac
        ;;
      *) PROVIDER="generic" ;;
    esac
    add_row "Detected provider" "INFO" "${PROVIDER} (${PROVIDER_ID:-inferred from ${K8S_GIT:-empty providerID / bare-metal}})"
  fi
else
  add_row "Detected provider" "WARN" "Skipped (${SKIP_REASON})"
fi

# Enforce GKE >= 1.37 control-plane requirement even when 0 nodes exist (M6, F11)
if { [ "${PROVIDER}" = "gke" ] || [[ "${K8S_GIT}" == *-gke.* ]]; } && [ -n "${K8S_MAJOR}" ] && [ -n "${K8S_MINOR_NUM}" ]; then
  if [ "${K8S_MAJOR}" -eq 1 ] && [ "${K8S_MINOR_NUM}" -lt 37 ]; then
    add_row "GKE version requirement" "FAIL" "GKE requires Kubernetes >= 1.37 on both control plane and all node pools (detected ${K8S_GIT:-v1.${K8S_MINOR_NUM}})"
  fi
fi

# 5. PodCertificateRequest & ClusterTrustBundle API check (tolerates partial discovery failures from unrelated aggregated APIs)
if [ "${CLUSTER_REACHABLE}" -eq 0 ]; then
  add_row "Certificate APIs" "WARN" "Skipped (${SKIP_REASON})"
else
  run_cap "${KUBECTL}" ${KCTL_TIMEOUT[@]+"${KCTL_TIMEOUT[@]}"} api-resources --api-group=certificates.k8s.io
  API_RC="${_RC}"
  API_RES="${_OUT}"
  API_ERR="${_ERR}"
  if [ "${API_RC}" -ne 0 ] && is_unauthorized "${API_RES} ${API_ERR}"; then
    add_row "Certificate APIs" "FAIL" "Authentication failed (Unauthorized) when inspecting certificates.k8s.io APIs"
  elif [ "${API_RC}" -ne 0 ] && is_forbidden "${API_RES} ${API_ERR}"; then
    add_row "Certificate APIs" "WARN" "Insufficient RBAC (Forbidden) to inspect certificates.k8s.io APIs"
  else
    MISSING_CERT_APIS=""
    grep -q 'podcertificaterequests' <<<"${API_RES}" || MISSING_CERT_APIS="${MISSING_CERT_APIS}podcertificaterequests "
    grep -q 'clustertrustbundles' <<<"${API_RES}" || MISSING_CERT_APIS="${MISSING_CERT_APIS}clustertrustbundles "
    if [ -z "${MISSING_CERT_APIS}" ]; then
      if [ "${API_RC}" -eq 0 ]; then
        add_row "Certificate APIs" "PASS" "certificates.k8s.io/podcertificaterequests & clustertrustbundles available"
      else
        add_row "Certificate APIs" "PASS" "certificates.k8s.io/podcertificaterequests & clustertrustbundles available (note: unrelated aggregated API discovery warning)"
      fi
    elif [ "${API_RC}" -ne 0 ] && [ -z "${API_RES}" ]; then
      add_row "Certificate APIs" "FAIL" "Failed to query certificates.k8s.io APIs"
    else
      add_row "Certificate APIs" "FAIL" "Missing required API(s): ${MISSING_CERT_APIS}(upgrade to K8s 1.37+ or enable beta cert APIs on 1.36)"
    fi
  fi
fi

# 6. ate.dev/v1 CRDs
if [ "${CLUSTER_REACHABLE}" -eq 0 ]; then
  add_row "Agent Substrate CRDs" "WARN" "Skipped (${SKIP_REASON})"
else
  run_cap "${KUBECTL}" ${KCTL_TIMEOUT[@]+"${KCTL_TIMEOUT[@]}"} get crd -o name
  CRD_RC="${_RC}"
  CRDS="${_OUT}"
  CRD_ERR="${_ERR}"
  if [ "${CRD_RC}" -ne 0 ] && is_forbidden "${CRD_ERR} ${CRDS}"; then
    add_row "Agent Substrate CRDs" "WARN" "Insufficient RBAC (Forbidden) to list cluster CRDs; cannot verify installation state"
  elif [ "${CRD_RC}" -ne 0 ]; then
    add_row "Agent Substrate CRDs" "WARN" "Could not list CRDs"
  elif grep -q 'workerpools.ate.dev' <<<"${CRDS}"; then
    add_row "Agent Substrate CRDs" "PASS" "workerpools.ate.dev registered"
  else
    add_row "Agent Substrate CRDs" "WARN" "workerpools.ate.dev not installed yet (fresh cluster)"
  fi
fi

# 7. ate-system pod health (verifies STATUS + READY; treats stale Evicted/Terminated/Shutdown pods as WARN, F11/F18)
if [ "${CLUSTER_REACHABLE}" -eq 0 ]; then
  add_row "ate-system control plane" "WARN" "Skipped (${SKIP_REASON})"
else
  run_cap "${KUBECTL}" ${KCTL_TIMEOUT[@]+"${KCTL_TIMEOUT[@]}"} -n ate-system get pods --no-headers
  POD_RC="${_RC}"
  ATE_PODS="${_OUT}"
  POD_ERR="${_ERR}"
  if [ "${POD_RC}" -ne 0 ] && is_forbidden "${POD_ERR} ${ATE_PODS}"; then
    add_row "ate-system control plane" "WARN" "Insufficient RBAC (Forbidden) to list pods in namespace ate-system"
  elif [ "${POD_RC}" -ne 0 ]; then
    add_row "ate-system control plane" "WARN" "Could not query pods in namespace ate-system"
  elif [ -n "${ATE_PODS}" ] && ! grep -qi 'No resources found' <<<"${ATE_PODS}"; then
    POD_STATS="$(awk '
      NF {
        ready = $2
        status = $3
        if (status == "Evicted" || status == "Terminated" || status == "Shutdown" || status == "NodeShutdown") { stale++; next }
        active++
        if (status == "Completed" || status == "Succeeded") next
        if (status == "Running") {
          n = split(ready, r, "/")
          if (n == 2 && r[1] + 0 == r[2] + 0 && r[2] + 0 > 0) next
        }
        bad++
      }
      END { printf "%d|%d|%d\n", active+0, bad+0, stale+0 }
    ' <<<"${ATE_PODS}")"
    IFS='|' read -r ACTIVE_PODS BAD_PODS STALE_PODS <<<"${POD_STATS}"
    if [ "${BAD_PODS}" -gt 0 ]; then
      add_row "ate-system control plane" "FAIL" "${BAD_PODS}/${ACTIVE_PODS} active pods not Ready or not Running in ate-system"
    elif [ "${ACTIVE_PODS}" -eq 0 ] && [ "${STALE_PODS}" -gt 0 ]; then
      add_row "ate-system control plane" "FAIL" "0 active pods running in ate-system (${STALE_PODS} Evicted/Terminated)"
    elif [ "${STALE_PODS}" -gt 0 ]; then
      add_row "ate-system control plane" "WARN" "${ACTIVE_PODS}/${ACTIVE_PODS} active pods Ready/Completed (${STALE_PODS} stale Evicted/Terminated pod(s) can be cleaned up)"
    else
      add_row "ate-system control plane" "PASS" "${ACTIVE_PODS}/${ACTIVE_PODS} pods Ready/Completed"
    fi
  else
    add_row "ate-system control plane" "WARN" "No pods found in namespace ate-system (Agent Substrate not installed yet)"
  fi
fi

# 8. Node compatibility, x86/amd64 arch, CPU homogeneity & GKE kubelet >= 1.37 check across ALL node pools (including ate-postgres/system-infra, F18)
if [ "${CLUSTER_REACHABLE}" -eq 0 ]; then
  add_row "Worker node compatibility" "WARN" "Skipped (${SKIP_REASON})"
else
  run_cap "${KUBECTL}" ${KCTL_TIMEOUT[@]+"${KCTL_TIMEOUT[@]}"} get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.metadata.labels.node\.kubernetes\.io/instance-type}{"|"}{.metadata.labels.cloud\.google\.com/gke-spot}{"|"}{.metadata.labels.cloud\.google\.com/gke-preemptible}{"|"}{.metadata.labels.cloud\.google\.com/gke-provisioning}{"|"}{.metadata.labels.sandbox\.gke\.io/runtime}{"|"}{.metadata.labels.autopilot\.gke\.io/autopilot-managed}{"|"}{.metadata.labels.ate\.dev/workloadType}{"|"}{.metadata.labels.cloud\.google\.com/gke-autopilot}{"|"}{.status.nodeInfo.kubeletVersion}{"|"}{.metadata.labels.kubernetes\.io/arch}{"\n"}{end}'
  NODES_RC="${_RC}"
  NODES_LINES="${_OUT}"
  NODES_ERR="${_ERR}"
  if [ "${NODES_RC}" -ne 0 ] && is_forbidden "${NODES_ERR} ${NODES_LINES}"; then
    add_row "Worker node compatibility" "WARN" "Insufficient RBAC (Forbidden) to inspect cluster nodes"
  elif [ "${NODES_RC}" -ne 0 ]; then
    add_row "Worker node compatibility" "WARN" "Could not inspect cluster nodes"
  elif [ -z "${NODES_LINES}" ]; then
    add_row "Worker node compatibility" "INFO" "0 nodes currently registered in cluster (scaled to zero)"
  else
    COMPAT_COUNT=0
    TOTAL_WORKER_CANDIDATES=0
    SYS_COUNT=0
    HAS_E2=0
    HAS_NON_X86=0
    HAS_KIND_NON_X86=0
    NON_X86_ARCH=""
    HAS_SPOT=0
    HAS_SANDBOX=0
    HAS_AUTOPILOT=0
    HAS_OLD_GKE_KUBELET=0
    COMPAT_TYPES_RAW=""

    while IFS='|' read -r _name itype spot preemp prov sandbox autopilot wtype autopilot2 kubelet arch; do
      [ -z "${_name}" ] && continue

      # F11/F18: Pure Bash kubelet version parse (zero subshells per node; 3000 nodes < 0.1s!)
      node_old_kubelet=0
      if [ "${PROVIDER}" = "gke" ] && [ -n "${kubelet}" ]; then
        _kv="${kubelet#v}"
        kmaj="${_kv%%.*}"
        _krest="${_kv#*.}"
        kmin="${_krest%%[!0-9]*}"
        case "${kmaj}" in ""|*[!0-9]*) kmaj="" ;; esac
        case "${kmin}" in ""|*[!0-9]*) kmin="" ;; esac
        if [ -n "${kmaj}" ] && [ -n "${kmin}" ] && [ "${kmaj}" -eq 1 ] && [ "${kmin}" -lt 37 ]; then
          HAS_OLD_GKE_KUBELET=1
          node_old_kubelet=1
        fi
      fi

      if [ "${wtype}" = "ate-postgres" ] || [ "${wtype}" = "ate-system-infra" ]; then
        SYS_COUNT=$((SYS_COUNT + 1))
        continue
      fi
      TOTAL_WORKER_CANDIDATES=$((TOTAL_WORKER_CANDIDATES + 1))
      node_bad="${node_old_kubelet}"
      if [[ "${itype}" == e2-* ]]; then
        HAS_E2=1
        node_bad=1
      fi
      if [ -n "${arch}" ] && [ "${arch}" != "amd64" ]; then
        NON_X86_ARCH="${arch}"
        if [ "${PROVIDER}" = "kind" ]; then
          HAS_KIND_NON_X86=1
        else
          HAS_NON_X86=1
          node_bad=1
        fi
      fi
      if [ -n "${sandbox}" ]; then
        HAS_SANDBOX=1
        node_bad=1
      fi
      if [ -n "${autopilot}" ] || [ "${autopilot2}" = "true" ]; then
        HAS_AUTOPILOT=1
        node_bad=1
      fi
      if [ "${spot}" = "true" ] || [ "${preemp}" = "true" ] || [ "${prov}" = "spot" ]; then
        HAS_SPOT=1
      fi
      if [ "${node_bad}" -eq 0 ]; then
        COMPAT_COUNT=$((COMPAT_COUNT + 1))
        if [ -n "${itype}" ]; then
          case $'\n'"${COMPAT_TYPES_RAW}" in
            *$'\n'"${itype}"$'\n'*) ;;
            *) COMPAT_TYPES_RAW="${COMPAT_TYPES_RAW}${itype}"$'\n' ;;
          esac
        fi
      fi
    done <<<"${NODES_LINES}"

    COMPAT_TYPES="$(awk 'NF' <<<"${COMPAT_TYPES_RAW}" | sort -u | tr '\n' ',' | sed 's/,$//')"
    COMPAT_TYPE_COUNT="$(awk 'NF' <<<"${COMPAT_TYPES_RAW}" | sort -u | wc -l | tr -d ' ')"
    NOTES=""
    [ "${HAS_AUTOPILOT}" -eq 1 ] && NOTES="${NOTES}GKE Autopilot nodes detected; "
    [ "${HAS_OLD_GKE_KUBELET}" -eq 1 ] && NOTES="${NOTES}GKE node pool kubelet < 1.37 detected (GKE requires >= 1.37 on all node pools); "
    [ "${HAS_E2}" -eq 1 ] && NOTES="${NOTES}e2-* mixed-CPU pool present (exempt on system-infra only, not for Workers); "
    [ "${HAS_NON_X86}" -eq 1 ] && NOTES="${NOTES}non-x86 (${NON_X86_ARCH}) node pool detected (Agent Substrate Workers require x86_64/amd64; Arm VMs are unsupported on GKE); "
    [ "${HAS_KIND_NON_X86}" -eq 1 ] && NOTES="${NOTES}local kind ${NON_X86_ARCH} node detected (microVM requires x86_64/amd64); "
    [ "${HAS_SANDBOX}" -eq 1 ] && NOTES="${NOTES}GKE Sandbox pool present (do not schedule Substrate Workers there); "
    [ "${HAS_SPOT}" -eq 1 ] && NOTES="${NOTES}Spot/Preemptible pool present (avoid for stateful actors); "

    if [ "${HAS_OLD_GKE_KUBELET}" -eq 1 ]; then
      add_row "Worker node compatibility" "FAIL" "Incompatible GKE node pool(s) on kubelet < 1.37 (${NOTES}compatible-workers=${COMPAT_COUNT}, system-infra=${SYS_COUNT})"
    elif [ "${TOTAL_WORKER_CANDIDATES}" -eq 0 ]; then
      add_row "Worker node compatibility" "INFO" "0 Worker-eligible nodes running (scaled to zero; system-infra-exempt=${SYS_COUNT})"
    elif [ "${COMPAT_COUNT}" -eq 0 ]; then
      add_row "Worker node compatibility" "FAIL" "No compatible Worker-eligible nodes found: ${NOTES}system-infra-nodes=${SYS_COUNT}"
    elif [ -n "${NOTES}" ]; then
      add_row "Worker node compatibility" "WARN" "${COMPAT_COUNT} compatible Worker node(s) (types=[${COMPAT_TYPES:-local}]), but pin WorkerPools via nodeSelector: ${NOTES}"
    elif [ "${COMPAT_TYPE_COUNT}" -gt 1 ]; then
      add_row "Worker node compatibility" "WARN" "Multiple compatible machine types ([${COMPAT_TYPES}]): pin one machine type per WorkerPool/ActorTemplate for MEMORY snapshots"
    else
      add_row "Worker node compatibility" "PASS" "Uniform compatible Worker nodes (count=${COMPAT_COUNT}, type=${COMPAT_TYPES:-local}, system-infra-exempt=${SYS_COUNT})"
    fi
  fi
fi

# Print structured Markdown table
echo "## Agent Substrate Preflight Summary"
echo ""
echo "| Check | Status | Details |"
echo "| :--- | :--- | :--- |"
for row in "${ROWS[@]}"; do
  echo "${row}"
done
echo ""
echo "Result: ${FAILURES} failure(s), ${WARNINGS} warning(s) (provider=${PROVIDER})."

if [ "${FAILURES}" -gt 0 ]; then
  exit 1
fi
exit 0
