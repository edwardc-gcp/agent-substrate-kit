#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
GUARD="${ROOT}/scripts/ate_guard.sh"
TMPDIR="$(mktemp -d)"
trap 'rm -rf "${TMPDIR}"' EXIT
PASS=0
FAIL=0

assert_agy() {
  local label="$1"
  local cmd="$2"
  local expected_decision="$3"
  local last_input="${4:-check kubectl pods and gcloud clusters}"
  local payload
  payload="$(python3 -c 'import json, sys; print(json.dumps({"toolCall": {"id": "toolu_01", "name": "run_command", "args": {"CommandLine": sys.argv[1]}}, "lastUserInput": sys.argv[2], "hookEventName": "PreToolUse"}))' "${cmd}" "${last_input}")"
  local out
  out="$(printf '%s' "${payload}" | bash "${GUARD}")"
  local got
  got="$(printf '%s' "${out}" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("decision", ""))')"
  if [ "${got}" = "${expected_decision}" ]; then
    echo "  [PASS] ${label} -> ${got}"
    PASS=$((PASS + 1))
  else
    echo "  [FAIL] ${label}: expected=${expected_decision}, got=${got} (raw=${out})" >&2
    FAIL=$((FAIL + 1))
  fi
}

assert_claude() {
  local label="$1"
  local cmd="$2"
  local expected_perm="$3"
  local payload
  payload="$(python3 -c 'import json, sys; print(json.dumps({"tool_name": "Bash", "tool_input": {"command": sys.argv[1]}}))' "${cmd}")"
  local out
  out="$(printf '%s' "${payload}" | bash "${GUARD}")"
  if [ -z "${expected_perm}" ]; then
    if [ -z "${out}" ]; then
      echo "  [PASS] [claude] ${label} -> allow (empty)"
      PASS=$((PASS + 1))
    else
      echo "  [FAIL] [claude] ${label}: expected empty allow, got=${out}" >&2
      FAIL=$((FAIL + 1))
    fi
    return
  fi
  local got
  got="$(printf '%s' "${out}" | python3 -c 'import json, sys; print(json.load(sys.stdin)["hookSpecificOutput"]["permissionDecision"])')"
  if [ "${got}" = "${expected_perm}" ]; then
    echo "  [PASS] [claude] ${label} -> ${got}"
    PASS=$((PASS + 1))
  else
    echo "  [FAIL] [claude] ${label}: expected=${expected_perm}, got=${got}" >&2
    FAIL=$((FAIL + 1))
  fi
}

echo "Running test_guard.sh..."

# Fast path & safe commands (even when lastUserInput mentions kubectl & gcloud)
assert_agy "Fast-path unrelated command (with noisy lastUserInput)" "pytest tests/ -q" "allow"
assert_agy "Safe kubectl ate get" "kubectl ate get actors -a day2-lab" "allow"
assert_agy "Safe kubectl ate --preview read-only get (client header only)" "kubectl ate --preview get csi-drivers" "allow"
assert_agy "Safe kubectl ate suspend" "kubectl ate suspend actor alice -a day2-lab --mode=sync" "allow"
assert_agy "M3: kubectl ate revert discards live state -> force_ask" "kubectl ate revert actor alice -a day2-lab" "force_ask"
assert_agy "Safe GKE c3 Standard cluster" "gcloud container clusters create ate-cluster --machine-type=c3-standard-4 --cluster-version=1.37" "allow"
assert_agy "Safe non-worker pod delete" "kubectl -n day2-lab delete pod triage-gateway-abc" "allow"
assert_agy "Plain help exemption" "kubectl ate delete actor --help" "allow"

# False-positive regression tests (unrelated work, quotes, heredocs, system-infra pools, L4)
assert_agy "FP: celery worker pod delete" "kubectl -n jobs delete pod celery-worker-7d9f5" "allow"
assert_agy "FP: sidekiq worker pods by label" "kubectl -n app delete pods -l app=sidekiq-worker" "allow"
assert_agy "FP: email-template-worker pod" "kubectl delete pod email-template-worker-0" "allow"
assert_agy "FP: private-worker pod" "kubectl delete pod private-worker-0" "allow"
assert_agy "FP: spark-workerpool pod" "kubectl delete pod spark-workerpool-0" "allow"
assert_agy "FP: *.private.dev CRD" "kubectl delete crd widgets.private.dev" "allow"
assert_agy "FP: Polkadot substrate validator cluster" "gcloud container clusters delete polkadot-substrate-validator --zone us-central1-a" "allow"
mkdir -p "${TMPDIR}/polkadot"
cat > "${TMPDIR}/polkadot/substrate-node.yaml" <<'YAML'
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: polkadot-validator
  namespace: polkadot
YAML
assert_agy "FP: Polkadot substrate-node manifest" "kubectl delete -f ${TMPDIR}/polkadot/substrate-node.yaml" "allow"
assert_agy "FP: quoted echo runbook line" "echo 'kubectl ate delete actor alice -a lab' >> RUNBOOK.md" "allow"
assert_agy "FP: git commit message prose" 'git commit -m "kubectl delete pod worker-0 caused outage"' "allow"
assert_agy "FP: heredoc writing teardown script" $'cat > teardown.sh <<\'EOF\'\nkubectl ate delete atespace demo\nEOF' "allow"
assert_agy "FP: unrelated Autopilot cluster" "gcloud container clusters create-auto web-frontend --region us-central1" "allow"
assert_agy "FP: unrelated GKE cluster delete" "gcloud container clusters delete scratch-test --zone us-central1-a" "allow"
assert_agy "FP: ate-postgres system pool on e2 (exempt per GKE docs)" "gcloud container node-pools create ate-postgres --cluster=ate-cluster --machine-type=e2-standard-8" "allow"
assert_agy "FP: chained echo --spot after safe c3 create" 'gcloud container clusters create ate-cluster --machine-type=c3-standard-4 && echo "--spot"' "allow"

# Rule 0: Server-side preview gates, ate-setup delete, cleanup-gcp (M2)
assert_agy "Force-ask cleanup-gcp" "cleanup-gcp --cluster ate-cluster" "force_ask"
assert_agy "Force-ask ate-setup delete ate-system" "ate-setup delete ate-system" "force_ask"
assert_agy "Force-ask go run ./cmd/ate-setup delete" "go run ./cmd/ate-setup delete demo counter" "force_ask"
assert_agy "Force-ask server-side --preview on ate-setup" "go run ./cmd/ate-setup deploy ate-system --preview=PerTemplateSnapshotLocation" "force_ask"
assert_agy "Force-ask ATE_PREVIEW env var with ate-setup" "ATE_PREVIEW=ExternalVolumes ate-setup deploy ate-system" "force_ask"
cat > "${TMPDIR}/ate-cfg.yaml" <<'YAML'
preview:
  - ExternalVolumes
YAML
assert_agy "Force-ask ate-setup --config containing preview:" "ate-setup deploy ate-system --config ${TMPDIR}/ate-cfg.yaml" "force_ask"

# Rule 1: Incompatible GKE flags on Substrate Worker pools (force_ask so operator can override)
assert_agy "Force-ask e2-* on substrate worker pool" "gcloud container node-pools create ate-workers --cluster=ate-cluster --machine-type e2-standard-4" "force_ask"
assert_agy "Force-ask node-pools update to e2-*" "gcloud container node-pools update ate-workers --cluster=ate-cluster --machine-type=e2-standard-4" "force_ask"
assert_agy "Force-ask Autopilot with gcloud global flag" "gcloud --project my-proj container clusters create-auto ate-prod --region us-central1" "force_ask"
assert_agy "Force-ask Spot on substrate node-pool" "gcloud container node-pools create ate-workers --cluster=ate-cluster --spot" "force_ask"
assert_agy "Force-ask Preemptible on substrate cluster" "gcloud container clusters create ate-cluster --machine-type=n2-standard-4 --preemptible" "force_ask"
assert_agy "Force-ask GKE Sandbox on substrate node-pool" "gcloud container node-pools create substrate-pool --cluster=ate-cluster --sandbox type=gvisor" "force_ask"
assert_agy "Force-ask Extended release channel on substrate cluster" "gcloud container clusters create ate-cluster --release-channel=extended" "force_ask"

# Rule 2: Substrate GKE cluster & node-pool delete / resize to 0
assert_agy "Force-ask GKE cluster delete" "gcloud container clusters delete ate-cluster --zone=us-central1-a" "force_ask"
assert_agy "Force-ask GKE node-pool delete" "gcloud container node-pools delete ate-workers --cluster=ate-cluster" "force_ask"
assert_agy "Force-ask GKE cluster resize to 0" "gcloud container clusters resize ate-cluster --node-pool ate-workers --num-nodes 0" "force_ask"
assert_agy "Bypass fix: gcloud --project= before container" "gcloud --project=my-proj container clusters delete ate-cluster --zone us-central1-a" "force_ask"
assert_agy "Bypass fix: gcloud --billing-project before container" "gcloud --billing-project my-bill container clusters delete ate-cluster" "force_ask"
assert_agy "Bypass fix: gcloud backslash-newline continuation" $'gcloud --project p \\\n  container clusters delete ate-prod' "force_ask"

# Rule 3: Destructive Agent Substrate deletes, control-plane wipes, M1 bypasses & L3 coverage
assert_agy "Force-ask kubectl ate delete tag" "kubectl ate delete tag pre-v2 -a day2-lab" "force_ask"
assert_agy "Force-ask kubectl ate delete plural actors" "kubectl ate delete actors alice -a day2-lab" "force_ask"
assert_agy "Force-ask kubectl ate admin remove-jwt-key" "kubectl ate admin remove-jwt-key --name pool --secret-namespace ate-system --key-id old" "force_ask"
assert_agy "Bypass fix: direct kubectl-ate binary with --context" "kubectl-ate --context prod delete atespace prod" "force_ask"
assert_agy "Bypass fix: kubectl ate --endpoint delete" "kubectl ate --endpoint https://ate.internal delete atespace prod" "force_ask"
assert_agy "Bypass fix: go run ./cmd/kubectl-ate delete" "go run ./cmd/kubectl-ate delete atespace prod" "force_ask"
assert_agy "Bypass fix: subshell ( ... )" "(kubectl ate delete atespace prod)" "force_ask"
assert_agy "Bypass fix: command substitution \$(...)" 'OUT=$(kubectl ate delete actor alice -a lab)' "force_ask"
assert_agy "Bypass fix: backticks" 'OUT=`kubectl ate delete actor alice -a lab`' "force_ask"
assert_agy "Bypass fix: background &" "echo hi & kubectl ate delete atespace prod" "force_ask"
assert_agy "Bypass fix: brace group { ...; }" "{ kubectl ate delete atespace prod; }" "force_ask"
assert_agy "Bypass fix: if/then keyword" "if true; then kubectl ate delete atespace prod; fi" "force_ask"
assert_agy "Bypass fix: for/do loop" 'for a in alice; do kubectl ate delete actor "$a" -a lab; done' "force_ask"
assert_agy "Bypass fix: negation !" "! kubectl ate delete atespace prod" "force_ask"
assert_agy "Bypass fix: kubectl backslash-newline continuation" $'kubectl --context prod \\\n  delete namespace ate-system' "force_ask"
assert_agy "Bypass fix: TYPE/NAME namespace/ate-system" "kubectl delete namespace/ate-system" "force_ask"
assert_agy "Bypass fix: TYPE/NAME workerpool/warm-pool" "kubectl delete workerpool/warm-pool" "force_ask"
assert_agy "Bypass fix: comma list workerpool,sandboxconfig --all" "kubectl delete workerpool,sandboxconfig --all" "force_ask"
assert_agy "Bypass fix: attached -nate-system pvc" "kubectl -nate-system delete pvc/data-postgres-0" "force_ask"
assert_agy "Bypass fix: -n=ate-system statefulset" "kubectl -n=ate-system delete sts postgres" "force_ask"
assert_agy "Bypass fix: --as system:admin value flag" "kubectl --as system:admin delete namespace ate-system" "force_ask"
assert_agy "Bypass fix: delete namespaces --all" "kubectl delete namespaces --all" "force_ask"
assert_agy "Bypass fix: delete crd --all" "kubectl delete crd --all" "force_ask"
assert_agy "Bypass fix: delete pvc --all -A" "kubectl delete pvc --all -A" "force_ask"
assert_agy "Bypass fix: delete -f manifests/ate-install/" "kubectl delete -f manifests/ate-install/" "force_ask"
assert_agy "Bypass fix: bash -euo pipefail -c" "bash -euo pipefail -c 'kubectl ate delete atespace prod'" "force_ask"
assert_agy "Bypass fix: bash --norc -o errexit -c" "bash --norc -o errexit -c 'kubectl ate delete atespace prod'" "force_ask"
assert_agy "Bypass fix: nice -n 10 wrapper" "nice -n 10 kubectl ate delete atespace prod" "force_ask"
assert_agy "Bypass fix: xargs --max-args 1 wrapper" "echo warm-gvisor-worker-0 | xargs --max-args 1 kubectl -n day2-lab delete pod" "force_ask"
assert_agy "Bypass fix: find -exec wrapper with {}" "find manifests -name 'workerpool*.yaml' -exec kubectl delete -f {} \;" "force_ask"
assert_agy "Bypass fix: ssh remote wrapper" "ssh ops@bastion 'kubectl ate delete atespace prod'" "force_ask"
assert_agy "Bypass fix: echo | sh wrapper" "echo 'kubectl ate delete atespace prod' | sh" "force_ask"
assert_agy "Bypass fix: bash <<EOF heredoc execution" $'bash <<EOF\nkubectl ate delete atespace prod\nEOF' "force_ask"
assert_agy "Bypass fix: opener remainder after cat <<EOF" $'cat <<EOF > x && kubectl delete ns ate-system\nhello\nEOF' "force_ask"
assert_agy "Bypass fix: kubectl delete -f - <<EOF with WorkerPool" $'kubectl delete -f - <<EOF\napiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: warm\nEOF' "force_ask"
assert_agy "Bypass fix: phantom heredoc in quotes" $'echo "<<EOF"\nkubectl ate delete atespace prod' "force_ask"
assert_agy "Bypass fix: here-string <<< followed by delete" $'grep -q prod <<< "prod staging"\nkubectl ate delete atespace prod' "force_ask"
assert_agy "Bypass fix: arithmetic shift << followed by delete" $'echo $((1 << 4))\nkubectl ate delete atespace prod' "force_ask"
assert_agy "Bypass fix: -h after -- positional separator" "kubectl ate delete atespace prod -- -h" "force_ask"
assert_agy "Bypass fix: newline --help bypass" $'kubectl ate --help\nkubectl ate delete atespace prod' "force_ask"
assert_agy "Bypass fix: trailing comment # --help bypass" "kubectl ate delete atespace prod  # docs: kubectl ate delete --help" "force_ask"
assert_agy "Bypass fix: fully-qualified workerpools.v1.ate.dev" "kubectl delete workerpools.v1.ate.dev warm-pool" "force_ask"

# Rule 4: Deleting Agent Substrate Worker Pods (narrowed to explicit prefixes, label, or Substrate ns --all)
assert_agy "Force-ask delete warm-gvisor worker pod" "kubectl -n day2-lab delete pod warm-gvisor-worker-0" "force_ask"
assert_agy "L1 FP: generic dask-worker-pool pod allowed" "kubectl -n data delete pod dask-worker-pool-0" "allow"
assert_agy "Force-ask delete all pods in warm-gvisor namespace" "kubectl delete pods --all -n warm-gvisor" "force_ask"
assert_agy "Force-ask delete worker pod by ate.dev/worker-pool label" "kubectl -n day2-lab delete pods -l ate.dev/worker-pool=agents" "force_ask"

# M6: Degraded mode without working python3 must fail safe to force_ask (never fail open!)
NOPY="${TMPDIR}/nopy_bin"
mkdir -p "${NOPY}"
for b in bash cat grep sed head tail awk sort tr wc env; do
  ln -sf "$(command -v "$b")" "${NOPY}/$b"
done
# Broken python3 stub simulating macOS Developer Tools stub (exits 1)
cat > "${NOPY}/python3" <<'SH'
#!/usr/bin/env bash
exit 1
SH
chmod +x "${NOPY}/python3"

DEG_PAYLOAD='{"toolCall":{"id":"t","name":"run_command","args":{"CommandLine":"kubectl ate delete atespace prod"}},"lastUserInput":"hi","hookEventName":"PreToolUse"}'
DEG_OUT="$(printf '%s' "${DEG_PAYLOAD}" | PATH="${NOPY}" bash "${GUARD}")"
if grep -qE '"decision"[[:space:]]*:[[:space:]]*"force_ask"' <<<"${DEG_OUT}" && grep -qi 'degraded' <<<"${DEG_OUT}"; then
  echo "  [PASS] M6 degraded mode (broken python3 stub) fails safe -> force_ask"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] M6 degraded mode failed open: ${DEG_OUT}" >&2
  FAIL=$((FAIL + 1))
fi

SAFE_NOPY_PAYLOAD='{"toolCall":{"id":"t","name":"run_command","args":{"CommandLine":"pytest tests/ -q"}},"lastUserInput":"kubectl","hookEventName":"PreToolUse"}'
SAFE_NOPY_OUT="$(printf '%s' "${SAFE_NOPY_PAYLOAD}" | PATH="${NOPY}" bash "${GUARD}")"
if grep -qE '"decision"[[:space:]]*:[[:space:]]*"allow"' <<<"${SAFE_NOPY_OUT}"; then
  echo "  [PASS] M6 fast-path unrelated command still allows without python3 -> allow"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] M6 fast-path broke without python3: ${SAFE_NOPY_OUT}" >&2
  FAIL=$((FAIL + 1))
fi

# M6: Multi-line JSON command with NO jq and NO python3 must fail safe (not silently allow)
NOPY_ONLY="${TMPDIR}/nopy_only_bin"
mkdir -p "${NOPY_ONLY}"
for b in bash cat grep sed head tail awk sort tr wc env; do
  ln -sf "$(command -v "$b")" "${NOPY_ONLY}/$b"
done
ML_PAYLOAD='{"toolCall":{"id":"t","name":"run_command","args":{"CommandLine":"echo hi\nkubectl ate delete atespace prod"}},"lastUserInput":"hi","hookEventName":"PreToolUse"}'
ML_OUT="$(printf '%s' "${ML_PAYLOAD}" | PATH="${NOPY_ONLY}" bash "${GUARD}")"
if grep -qE '"decision"[[:space:]]*:[[:space:]]*"force_ask"' <<<"${ML_OUT}" && grep -qi 'degraded' <<<"${ML_OUT}"; then
  echo "  [PASS] M6 multi-line command without jq/python3 fails safe -> force_ask"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] M6 multi-line command without jq/python3 failed open: ${ML_OUT}" >&2
  FAIL=$((FAIL + 1))
fi

# SIGPIPE regression test (>100 KB command must deterministically return force_ask 10/10 times)
BIG_OK=1
TMP_BIG="${TMPDIR}/big.json"
python3 - <<'PY' > "${TMP_BIG}"
import json
cmd = "kubectl ate delete atespace prod; cat <<'EOF'\n" + ("x" * 120000) + "\nEOF"
print(json.dumps({"toolCall": {"id": "t", "name": "run_command", "args": {"CommandLine": cmd}}, "lastUserInput": "hi", "hookEventName": "PreToolUse"}))
PY
for _ in $(seq 1 10); do
  got="$(bash "${GUARD}" < "${TMP_BIG}" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("decision",""))')"
  if [ "${got}" != "force_ask" ]; then
    BIG_OK=0
    break
  fi
done
if [ "${BIG_OK}" -eq 1 ]; then
  echo "  [PASS] Large 120KB command (10/10 deterministic, no SIGPIPE) -> force_ask"
  PASS=$((PASS + 1))
else
  echo "  [FAIL] Large 120KB command failed open (SIGPIPE)" >&2
  FAIL=$((FAIL + 1))
fi

# Claude Code payload compatibility check
assert_claude "Claude allow safe cmd" "kubectl ate get workers" ""
assert_claude "Claude ask e2-* on ate worker pool" "gcloud container node-pools create ate-workers --cluster=ate-cluster --machine-type=e2-standard-4" "ask"
assert_claude "Claude ask cluster delete" "gcloud container clusters delete ate-cluster" "ask"

echo "test_guard.sh: ${PASS} passed, ${FAIL} failed."
[ "${FAIL}" -eq 0 ]
