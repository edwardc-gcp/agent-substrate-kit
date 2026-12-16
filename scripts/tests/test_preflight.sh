#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PREFLIGHT="${ROOT}/scripts/ate_preflight.sh"
STUB="${ROOT}/scripts/tests/stub_kubectl"
PASS=0
FAIL=0

run_case() {
  local label="$1"
  local scenario="$2"
  local expect_rc="$3"
  local expect_pattern="$4"
  local mode="${5:-full}"   # full | nojq_nopy | py_only
  local forbid_pattern="${6:-}"

  local out=""
  local rc=0
  if [ "${mode}" = "nojq_nopy" ] || [ "${mode}" = "py_only" ]; then
    local tmpbin
    tmpbin="$(mktemp -d)"
    for b in bash cat grep sed head tail awk sort tr wc env; do
      ln -sf "$(command -v "$b")" "${tmpbin}/$b"
    done
    if [ "${mode}" = "py_only" ]; then
      ln -sf "$(command -v python3)" "${tmpbin}/python3"
    fi
    out="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="${scenario}" PATH="${tmpbin}" bash "${PREFLIGHT}" 2>&1)" || rc=$?
    rm -rf "${tmpbin}"
  else
    out="$(KUBECTL_BIN="${STUB}" STUB_SCENARIO="${scenario}" bash "${PREFLIGHT}" 2>&1)" || rc=$?
  fi

  local ok=1
  if [ "${rc}" -ne "${expect_rc}" ] || ! grep -qE "${expect_pattern}" <<<"${out}"; then
    ok=0
  fi
  if [ -n "${forbid_pattern}" ] && grep -qE "${forbid_pattern}" <<<"${out}"; then
    ok=0
  fi

  if [ "${ok}" -eq 1 ]; then
    echo "  [PASS] ${label} (rc=${rc})"
    PASS=$((PASS + 1))
  else
    echo "  [FAIL] ${label}: expected rc=${expect_rc} matching '${expect_pattern}' (forbid='${forbid_pattern}'), got rc=${rc}" >&2
    printf '%s\n' "${out}" >&2
    FAIL=$((FAIL + 1))
  fi
}

echo "Running test_preflight.sh..."
run_case "Healthy GKE 1.37 c3 cluster" "gke_healthy" 0 "provider=gke"
run_case "H2 regression: Healthy GKE 1.37 with python3 present and NO jq" "gke_healthy" 0 "PASS.*v1\.37.*provider=gke|provider=gke" "py_only" "API server unreachable"
run_case "Valid 3-tier GKE (e2 system/postgres pools + uniform c3 workers)" "gke_mixed_valid" 0 "PASS.*system-infra-exempt=2"
run_case "Healthy local kind cluster (no gcloud)" "kind_healthy" 0 "provider=kind"
run_case "Healthy EKS 1.36 cluster (warns on 1.36)" "eks_healthy" 0 "provider=eks"
run_case "Reachable bare-metal cluster missing clustertrustbundles FAILS" "baremetal_missing_ctb" 1 "Missing required API.*clustertrustbundles"
run_case "Unreachable API server (with jq) FAILS" "unreachable" 1 "API server unreachable"
run_case "Unreachable API server (python3 present, no jq) FAILS" "unreachable" 1 "API server unreachable" "py_only"
run_case "Unreachable API server (pure POSIX sed, no jq/python3) FAILS" "unreachable" 1 "API server unreachable" "nojq_nopy"
run_case "M3: Namespace-scoped RBAC Forbidden reports WARN, not fresh cluster/bare-metal" "rbac_forbidden" 0 "Insufficient RBAC \(Forbidden\)" "full" "bare-metal|fresh cluster|not installed yet"
run_case "M3: ate-system pods 0/2 Running FAILS (READY column checked)" "ate_pods_not_ready" 1 "FAIL.*1/2 active pods not Ready"
run_case "M3: Worker pools scaled to zero reports INFO (not PASS)" "scale_to_zero" 0 "INFO.*0 Worker-eligible nodes" "full" "PASS.*count=0"
run_case "M6: Partial aggregated API discovery failure still PASSES cert APIs" "partial_discovery" 0 "Certificate APIs \| PASS"
run_case "M6: Expired credentials (Unauthorized) reports Authentication failed (not unreachable)" "unauthorized" 1 "Authentication failed.*Unauthorized" "full" "API server unreachable"
run_case "M6: GKE 1.36 control plane FAILS (GKE requires >= 1.37)" "gke_136" 1 "GKE version requirement \| FAIL"
run_case "M6: GKE 1.36 worker node kubelet FAILS (GKE requires >= 1.37)" "gke_old_kubelet" 1 "kubelet < 1\.37"
run_case "F18: GKE 1.36 ate-postgres system pool kubelet FAILS (all GKE pools must be >= 1.37)" "gke_sys_old_kubelet" 1 "kubelet < 1\.37"
run_case "F18: Stale Evicted pod in ate-system reports WARN (not FAIL) when active pods are Ready" "ate_pods_evicted" 0 "ate-system control plane \| WARN .*Evicted"
run_case "F18: Client-go warning on stderr does not turn GKE 1.36 into generic (still FAILS)" "gke_136_clientgo_warn" 1 "GKE version requirement \| FAIL" "full" "provider=generic"
run_case "F11: Stale GKE Terminated/Shutdown/NodeShutdown pods report WARN (not FAIL)" "ate_pods_terminated" 0 "ate-system control plane \| WARN .*3 stale Evicted/Terminated"
run_case "F11: GKE 1.36 control plane with 0 nodes infers GKE from -gke. and FAILS" "gke_136_zero_nodes" 1 "GKE version requirement \| FAIL" "full" "provider=unknown-empty"
run_case "F11: Missing gke-gcloud-auth-plugin reports auth plugin error (not unreachable)" "missing_gke_auth_plugin" 1 "Missing kubeconfig auth plugin" "full" "API server unreachable"
run_case "F11: Empty serverVersion fields report unparseable (not unreachable)" "empty_server_major" 1 "serverVersion major/minor fields are empty" "full" "API server unreachable"
run_case "L6/F11: 0-node jsonpath index error infers GKE cleanly without template error" "empty_nodes_err" 0 "Detected provider \| INFO \| gke .*0 nodes currently registered" "full" "Error executing template"
run_case "All-e2 / Sandbox GKE cluster FAILS" "gke_e2_only" 1 "No compatible Worker-eligible nodes"
run_case "All-ARM64 (non-x86) GKE cluster FAILS" "gke_arm64_only" 1 "non-x86 \(arm64\).*require x86_64/amd64"
run_case "Mixed ARM64 + C3-amd64 GKE cluster WARNS to pin amd64" "gke_mixed_arm64" 0 "Worker node compatibility \| WARN .*non-x86 \(arm64\)"
run_case "Local kind ARM64 node WARNS (does not fail local dev)" "kind_arm64" 0 "Worker node compatibility \| WARN .*local kind arm64"
run_case "GKE Autopilot cluster FAILS" "gke_autopilot" 1 "GKE Autopilot nodes detected"
run_case "Unsupported Kubernetes 1.35 FAILS" "old_k8s" 1 "unsupported"

echo "test_preflight.sh: ${PASS} passed, ${FAIL} failed."
[ "${FAIL}" -eq 0 ]
