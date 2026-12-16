#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VALIDATE="${ROOT}/scripts/ate_validate.sh"
TMPDIR="$(mktemp -d)"
trap 'rm -rf "${TMPDIR}"' EXIT

PASS=0
FAIL=0

check_case() {
  local label="$1"
  local file="$2"
  local expect_rc="$3"
  local expect_pattern="$4"

  local out=""
  local rc=0
  out="$(bash "${VALIDATE}" "${file}" 2>&1)" || rc=$?
  if [ "${rc}" -eq "${expect_rc}" ] && grep -qE "${expect_pattern}" <<<"${out}"; then
    echo "  [PASS] ${label} (rc=${rc})"
    PASS=$((PASS + 1))
  else
    echo "  [FAIL] ${label}: expected rc=${expect_rc} matching '${expect_pattern}', got rc=${rc}" >&2
    printf '%s\n' "${out}" >&2
    FAIL=$((FAIL + 1))
  fi
}

echo "Running test_validate.sh..."

# 1. Valid template + benign secret-like env names & disk path (M4 FP guard)
cat > "${TMPDIR}/good.yaml" <<'YAML'
apiVersion: ate.dev/v1
kind: WorkerPool
metadata:
  name: warm-gvisor-pool
  namespace: day2-lab
spec:
  replicas: 1
---
metadata:
  atespace: day2-lab
  name: triage-bot-v2
workerSelector:
  matchLabels:
    pool: warm-gvisor
containers:
- name: agent
  image: us-central1-docker.pkg.dev/demo/repo/agent@sha256:abcdef0123456789
  env:
  - name: GEMINI_API_TOKEN
    value: placeholder-injected-by-atenet-egress
  - name: MAX_OUTPUT_TOKENS
    value: "8192"
  - name: TOKENIZER_PATH
    value: /models/tokenizer.json
  - name: SECRET_MANAGER_PROJECT
    value: my-prod-gcp-project-48291
  - name: GOOGLE_APPLICATION_CREDENTIALS
    value: /var/secrets/gcp/workload-identity-config.json
  - name: TOKEN_AUDIENCE
    value: https://iam.googleapis.com/projects/12345/locations/global/workloadIdentityPools/pool
  - name: PASSWORD_MIN_LENGTH
    value: "12"
  wakeupProbe:
    httpGet:
      path: /readyz
      port: 80
  volumeMounts:
  - name: workspace
    mountPath: /mnt/disks/disk-0123456789abcdef0123456789abcdef
snapshotConfig:
  preferredFidelity: SNAPSHOT_FIDELITY_MEMORY
volumes:
- name: workspace
  durableDir: {}
YAML

# 2. List-first '- image: :latest' + sk-proj- key
cat > "${TMPDIR}/bad_list_first.yaml" <<'YAML'
metadata:
  atespace: day2-lab
  name: coder-v1
containers:
- image: us-docker.pkg.dev/demo/repo/agent:latest
  name: agent
  env:
  - name: LLM_KEY
    value: sk-proj-AbCdEf0123456789xyzXYZ
volumes:
- name: workspace
  durableDir: {}
YAML

# 3. M4 secrets: GITHUB_TOKEN, HF_TOKEN, SLACK_BOT_TOKEN, short DB_PASSWORD, short API_KEY, value-before-name, DATABASE_URL, AUTHORIZATION
# Assemble synthetic test tokens dynamically so source files never hold secret-like literals.
FAKE_GH_TOK="ghp_""AbCdEfGhIjKlMnOpQrStUvWxYz012345"
FAKE_HF_TOK="hf_""AbCdEfGhIjKlMnOpQrStUvWxYz012345"
FAKE_SLACK_TOK="xoxb-""123456789012-1234567890123-AbCdEfGhIjKlMnOpQrStUvWx"
cat > "${TMPDIR}/bad_secrets_m4.yaml" <<YAML
metadata:
  atespace: day2-lab
  name: leaky-bot
containers:
- name: agent
  image: us-docker.pkg.dev/demo/repo/agent@sha256:abcdef0123456789
  env:
  - name: GITHUB_TOKEN
    value: ${FAKE_GH_TOK}
  - name: HF_TOKEN
    value: ${FAKE_HF_TOK}
  - name: SLACK_BOT_TOKEN
    value: ${FAKE_SLACK_TOK}
  - name: DATABASE_URL
    value: postgres://appuser:S3cr3tP4ss@10.0.0.5:5432/prod
  - name: AUTHORIZATION
    value: Bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.payload
  - name: DB_PASSWORD
    value: "Tr0ub4dor&3"
  - value: "abc123secret"
    name: API_KEY
volumes:
- name: workspace
  durableDir: {}
YAML

# 4. JSON manifest with :latest, AIza key, readyz
cat > "${TMPDIR}/bad_json.json" <<'JSON'
{"metadata": {"atespace": "lab", "name": "t"},
 "containers": [{"name": "a", "image": "repo/agent:latest",
   "env": [{"name": "GEMINI_API_KEY", "value": "AIzaSyD-REAL-LOOKING-KEY-1234567890abc"}],
   "readyz": {"httpGet": {"path": "/readyz", "port": 80}}}]}
JSON

# 5. M5: BOM-prefixed JSON, invalid trailing-comma JSON, kind: List JSON
printf '\xef\xbb\xbf{"metadata":{"atespace":"lab","name":"t"},"containers":[{"name":"a","image":"r/a:latest","env":[{"name":"GEMINI_API_KEY","value":"AIzaSyD-REAL-LOOKING-KEY-1234567890abc"}]}]}\n' > "${TMPDIR}/bom.json"
printf '{"metadata":{"atespace":"lab","name":"t"},"containers":[{"name":"a","image":"r/a:latest",},]}\n' > "${TMPDIR}/trailing_comma.json"
cat > "${TMPDIR}/k8s_list.json" <<'JSON'
{"apiVersion": "v1", "kind": "List", "items": [
  {"metadata": {"atespace": "lab", "name": "t"}, "containers": [{"name": "a", "image": "r/a:latest"}], "volumes": [{"name": "w", "durableDir": {}}]}
]}
JSON

# 6. M5: --- # comment separator, nested kind:, flow-style YAML, anchor/alias, upstream v1.0 volumes[].external
cat > "${TMPDIR}/multidoc_comment.yaml" <<'YAML'
apiVersion: ate.dev/v1
kind: WorkerPool
metadata:
  name: wp
--- # second document is an ActorTemplate
metadata:
  atespace: lab
  name: t
containers:
- name: agent
  image: r/a:latest
volumes:
- name: w
  durableDir: {}
YAML

cat > "${TMPDIR}/nested_kind.yaml" <<'YAML'
metadata:
  atespace: lab
  name: t
  annotations:
    kind: NotAResourceKind
containers:
- name: agent
  image: r/a:latest
volumes:
- name: w
  durableDir: {}
YAML

cat > "${TMPDIR}/flow.yaml" <<'YAML'
metadata: {atespace: lab, name: t}
containers: [{name: agent, image: "r/a:latest"}]
volumes: [{name: w, durableDir: {}}]
YAML

cat > "${TMPDIR}/anchor_alias.yaml" <<'YAML'
x-img: &img us-docker.pkg.dev/p/r/agent@sha256:0123456789abcdef
metadata:
  atespace: lab
  name: t
containers:
- name: agent
  image: *img
volumes:
- name: w
  durableDir: {}
YAML

cat > "${TMPDIR}/v1_csi.yaml" <<'YAML'
metadata:
  atespace: lab
  name: coder-csi
containers:
- name: agent
  image: us-docker.pkg.dev/p/r/agent@sha256:0123456789abcdef
volumes:
- name: repo
  external:
    template:
      capacityBytes: 10737418240
      externalVolumeClass:
        name: filestore
YAML

# 7. M5: WorkerPool NotIn e2 + DoesNotExist sandbox.gke.io/runtime + pool-level nvidia.com/gpu (0 errors!)
cat > "${TMPDIR}/wp_affinity_safe.yaml" <<'YAML'
apiVersion: ate.dev/v1
kind: WorkerPool
metadata:
  name: safe-wp
spec:
  template:
    spec:
      affinity:
        nodeAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            nodeSelectorTerms:
            - matchExpressions:
              - key: node.kubernetes.io/instance-type
                operator: NotIn
                values:
                - e2-standard-4
              - key: sandbox.gke.io/runtime
                operator: DoesNotExist
YAML

cat > "${TMPDIR}/good_cc_no_spot.yaml" <<'YAML'
apiVersion: cloud.google.com/v1
kind: ComputeClass
metadata:
  name: ate-workers
spec:
  priorities:
  - machineFamily: c3
    spot: false
  # never schedule on cloud.google.com/gke-spot nodes
YAML

cat > "${TMPDIR}/bad_computeclass.yaml" <<'YAML'
apiVersion: cloud.google.com/v1
kind: ComputeClass
metadata:
  name: bad-cc
spec:
  priorities:
  - machineType: e2-standard-4
    spot: true
  - podFamily: general-purpose
  nodePoolConfig:
    sandbox:
      type: microvm
YAML

cat > "${TMPDIR}/sandbox_confusion.yaml" <<'YAML'
apiVersion: extensions.agents.x-k8s.io/v1alpha1
kind: SandboxTemplate
metadata:
  name: wrong-product
YAML

mkdir -p "${TMPDIR}/bin_dir"
printf 'kind: WorkerPool\nmetadata:\n  name: \xff\xfe\n' > "${TMPDIR}/bin_dir/nonutf8.yaml"

# M7: machineFamily: e2, cloud.google.com/machine-family: e2 (YAML & JSON), YAML kind: List
cat > "${TMPDIR}/cc_family_e2.yaml" <<'YAML'
apiVersion: cloud.google.com/v1
kind: ComputeClass
metadata:
  name: ate-workers
spec:
  priorities:
  - machineFamily: e2
YAML

cat > "${TMPDIR}/wp_family_e2.yaml" <<'YAML'
apiVersion: ate.dev/v1
kind: WorkerPool
metadata:
  name: warm-gvisor
spec:
  nodeSelector:
    cloud.google.com/machine-family: e2
YAML

cat > "${TMPDIR}/yaml_list_e2.yaml" <<'YAML'
apiVersion: v1
kind: List
items:
- apiVersion: ate.dev/v1
  kind: WorkerPool
  metadata:
    name: pool-a
  spec:
    nodeSelector:
      cloud.google.com/machine-family: e2
YAML

# L2 FP: stage-e2-workers name, Bearer prose, flow image volume, Helm {{ ... }}, Secret Manager/KMS paths
cat > "${TMPDIR}/l2_benign.yaml.tmpl" <<'YAML'
apiVersion: ate.dev/v1
kind: WorkerPool
metadata:
  name: stage-e2-workers
spec:
  replicas: 2
---
metadata:
  atespace: lab
  name: good-agent
containers:
- name: agent
  image: us-docker.pkg.dev/p/r/a@sha256:0123456789abcdef
  env:
  - name: GEMINI_API_KEY
    value: "{{ .Values.geminiApiKey }}"
  - name: DB_PASSWORD_SECRET
    value: projects/my-proj/secrets/db-password/versions/latest
  - name: KMS_KEY_ID
    value: projects/my-proj/locations/global/keyRings/ring/cryptoKeys/k1
  - name: AUTH_NOTE
    value: "Bearer authentication is handled by atenet"
volumes:
- name: w
  durableDir: {}
- name: oci-img
  image: {reference: "us-docker.pkg.dev/p/r/data@sha256:0123456789abcdef"}
YAML

# L2 recall: block scalar secret, multi-line flow env, DB_PASSWORD: postgres, redis://:pass@, Slack webhook, args secret
FAKE_SLACK_HOOK="https://hooks.slack.com/""services/T00000001/B00000002/AbCdEfGhIjKlMnOpQrStUvWx"
cat > "${TMPDIR}/l2_recall.yaml" <<YAML
metadata:
  atespace: lab
  name: leaky-l2
containers:
- name: agent
  image: us-docker.pkg.dev/p/r/a@sha256:0123456789abcdef
  args: ["--api-key=supersecret99"]
  env: [
    {
      name: DB_PASSWORD,
      value: postgres
    },
    {
      name: REDIS_URL,
      value: "redis://:myredispass@10.0.0.2:6379/0"
    },
    {
      name: SLACK_WEBHOOK_URL,
      value: "${FAKE_SLACK_HOOK}"
    }
  ]
volumes:
- name: w
  durableDir: {}
YAML

cat > "${TMPDIR}/l2_block_scalar.yaml" <<'YAML'
metadata:
  atespace: lab
  name: leaky-block
containers:
- name: agent
  image: us-docker.pkg.dev/p/r/a@sha256:0123456789abcdef
  env:
  - name: OPENAI_API_KEY
    value: |
      sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789
volumes:
- name: w
  durableDir: {}
YAML

ln -s /nonexistent/broken_target.yaml "${TMPDIR}/broken_link.yaml"

# F10: Mismatched flow brackets must finish cleanly without hanging or OOM
cat > "${TMPDIR}/f10_mismatched.yaml" <<'YAML'
metadata:
  atespace: lab
  name: t
containers:
- name: agent
  image: us-docker.pkg.dev/p/r/a@sha256:0123456789abcdef
  env: [{name: A, value: "1"},
    {name: B, value: "2"]
  args: ["--port", "8080"}]
volumes:
- name: w
  durableDir: {}
YAML

# F17: Sequence merge `- <<: *base`, placeholder `sk-xxxx...`, multi-line plain scalar, tsconfig skip
cat > "${TMPDIR}/f17_seq_merge.yaml" <<'YAML'
x-base: &base
  name: agent
  image: repo/agent:latest
metadata:
  atespace: lab
  name: t
containers:
- <<: *base
volumes:
- name: w
  durableDir: {}
YAML

cat > "${TMPDIR}/f17_placeholder_and_multiline.yaml" <<'YAML'
metadata:
  atespace: lab
  name: t
containers:
- name: agent
  image: us-docker.pkg.dev/p/r/a@sha256:0123456789abcdef
  env:
  - name: OPENAI_API_KEY
    value: sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxx
  - name: MULTI_SECRET
    value: prefix
      sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789
volumes:
- name: w
  durableDir: {}
YAML

mkdir -p "${TMPDIR}/f17_dir/.vscode"
printf '{\n  // JSONC comment\n  "compilerOptions": {},\n}\n' > "${TMPDIR}/f17_dir/tsconfig.json"
printf '{\n  /* Angular JSONC */\n  "extends": "./tsconfig.json"\n}\n' > "${TMPDIR}/f17_dir/tsconfig.app.json"
printf '{\n  // VS Code extensions\n  "recommendations": []\n}\n' > "${TMPDIR}/f17_dir/.vscode/extensions.json"
printf 'apiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: ok\n' > "${TMPDIR}/f17_dir/wp.yaml"

# F6: Upstream .yaml.tmpl with standalone ${...} placeholder lines + unparsed/malformed YAML reporting
cat > "${TMPDIR}/f6_tmpl_good.yaml.tmpl" <<'YAML'
metadata:
  atespace: ate-demo-counter
  name: counter
containers:
- name: counter
  image: ko://go.ate.dev/substrate/demos/counter
  command:
  - /ko-app/counter
${VALIDATE_EXISTING_FILE_PATH_ARG}
  volumeMounts:
  - name: data
    mountPath: /home/counter
${EXTERNAL_VOLUME_MOUNTS}
volumes:
- name: data
  durableDir: {}
${EXTERNAL_VOLUMES}
YAML

cat > "${TMPDIR}/f6_tmpl_injected.yaml.tmpl" <<'YAML'
metadata:
  atespace: ate-demo-counter
  name: counter
containers:
- name: counter
  image: ko://go.ate.dev/substrate/demos/counter
${VALIDATE_EXISTING_FILE_PATH_ARG}
  env:
  - name: GEMINI_API_KEY
    value: AIzaSyD3m0K3yR3alL00k1ngV4lu3xyz12345678
  readyz:
    path: /ready
  image: r/agent:latest
volumes:
- name: data
  durableDir: {}
YAML

cat > "${TMPDIR}/f6_broken_flow.yaml" <<'YAML'
kind: ActorTemplate
containers:
- {name: a, image: r/a:latest
volumes: [{name: w, durableDir: {}}]
YAML

# F12: /dev/shm allowed; /dev, /dev/pts/0, /proc/self, /sys/fs rejected; 100k-deep JSON; next-line & quoted multiline secrets
cat > "${TMPDIR}/f12_dev_shm.yaml" <<'YAML'
kind: ActorTemplate
containers:
- name: a
  image: r/a@sha256:0123456789abcdef
  volumeMounts:
  - name: shm
    mountPath: /dev/shm
volumes:
- name: w
  durableDir: {}
YAML

cat > "${TMPDIR}/f12_bad_mounts.yaml" <<'YAML'
kind: ActorTemplate
containers:
- name: a
  image: r/a@sha256:0123456789abcdef
  volumeMounts:
  - name: m1
    mountPath: /dev
  - name: m2
    mountPath: /dev/pts/0
  - name: m3
    mountPath: /proc/self
  - name: m4
    mountPath: /sys/fs/cgroup
volumes:
- name: w
  durableDir: {}
YAML

python3 -c 'print("[" * 50000 + "0" + "]" * 50000)' > "${TMPDIR}/f12_deep.json"

cat > "${TMPDIR}/f12_multiline_secrets.yaml" <<'YAML'
kind: ActorTemplate
containers:
- name: a
  image: r/a@sha256:0123456789abcdef
  env:
  - name: NEXTLINE_KEY
    value:
      sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789
  - name: QUOTED_MULTI
    value: "prefix
      ghp_1234567890abcdef1234567890abcdef1234"
  args:
  - prefix
    AIzaSyD3m0K3yR3alL00k1ngV4lu3xyz12345678
volumes:
- name: w
  durableDir: {}
YAML

check_case "Valid ate.dev/v1 + benign secret names + /mnt/disks/disk- path pass" "${TMPDIR}/good.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "Catches list-first '- image: :latest' and sk-proj- key" "${TMPDIR}/bad_list_first.yaml" 1 "2 error\(s\)"
check_case "M4: Catches GitHub/HF/Slack/DB URL/Bearer (5 errors) + short DB_PASSWORD & value-before-name API_KEY (2 warnings)" "${TMPDIR}/bad_secrets_m4.yaml" 1 "5 error\(s\), 2 warning\(s\)"
check_case "Catches JSON manifest :latest, AIza key, and readyz" "${TMPDIR}/bad_json.json" 1 "3 error\(s\)"
check_case "M5: BOM-prefixed JSON catches :latest and AIza key" "${TMPDIR}/bom.json" 1 "2 error\(s\)"
check_case "M5: Invalid trailing-comma JSON emits syntax error (no silent pass)" "${TMPDIR}/trailing_comma.json" 1 "Invalid JSON syntax"
check_case "M5: kind: List JSON unpacks items and catches :latest" "${TMPDIR}/k8s_list.json" 1 "1 error\(s\)"
check_case "M5: '--- # comment' separator splits docs and catches :latest" "${TMPDIR}/multidoc_comment.yaml" 1 "1 error\(s\)"
check_case "M5: Nested 'kind:' does not shadow ActorTemplate checks" "${TMPDIR}/nested_kind.yaml" 1 "1 error\(s\)"
check_case "M5: Flow-style YAML ActorTemplate catches :latest" "${TMPDIR}/flow.yaml" 1 "1 error\(s\)"
check_case "M5: YAML anchor & alias resolving to pinned digest passes" "${TMPDIR}/anchor_alias.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "M5: Upstream v1.0 volumes[].external.template passes with 0 warnings" "${TMPDIR}/v1_csi.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "M5: NotIn e2-* and DoesNotExist sandbox.gke.io/runtime pass with 0 errors" "${TMPDIR}/wp_affinity_safe.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "Allows ComputeClass with spot: false and comment mentioning gke-spot" "${TMPDIR}/good_cc_no_spot.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "Catches e2-*, podFamily, GKE sandbox.type and warns on spot: true" "${TMPDIR}/bad_computeclass.yaml" 1 "3 error\(s\), 1 warning\(s\)"
check_case "Warns on GKE Agent Sandbox confusion" "${TMPDIR}/sandbox_confusion.yaml" 0 "GKE Agent Sandbox"
check_case "Handles non-UTF-8 file without Python crash" "${TMPDIR}/bin_dir" 0 "Validated 1 file"
check_case "M7: ComputeClass machineFamily: e2 caught" "${TMPDIR}/cc_family_e2.yaml" 1 "1 error\(s\)"
check_case "M7: WorkerPool nodeSelector machine-family: e2 caught" "${TMPDIR}/wp_family_e2.yaml" 1 "1 error\(s\)"
check_case "M7: YAML kind: List unpacked and catches e2" "${TMPDIR}/yaml_list_e2.yaml" 1 "1 error\(s\)"
check_case "L2 FP: stage-e2-workers, Bearer prose, image {reference}, Helm {{}}, Secret Manager/KMS pass" "${TMPDIR}/l2_benign.yaml.tmpl" 0 "0 error\(s\), 0 warning\(s\)"
check_case "L2 recall: redis://:pass@, Slack webhook, multi-line flow DB_PASSWORD: postgres & args secret" "${TMPDIR}/l2_recall.yaml" 1 "2 error\(s\), 2 warning\(s\)"
check_case "L2 recall: block-scalar secret value: | caught" "${TMPDIR}/l2_block_scalar.yaml" 1 "1 error\(s\)"
check_case "L2: broken symlink reports clean error with summary (no traceback)" "${TMPDIR}/broken_link.yaml" 1 "Broken symlink.*Validated 1 file|Validated 1 file"
check_case "F10/F6: mismatched flow brackets terminate cleanly and report malformed YAML" "${TMPDIR}/f10_mismatched.yaml" 1 "Malformed YAML flow mapping"
check_case "F17: sequence merge '- <<: *base' catches :latest at exact line" "${TMPDIR}/f17_seq_merge.yaml" 1 ":8: Mutable"
check_case "F17: exempts sk-xxxx placeholder and catches multi-line plain scalar secret" "${TMPDIR}/f17_placeholder_and_multiline.yaml" 1 "1 error\(s\), 0 warning\(s\)"
check_case "F12/F17: directory scan skips JSONC tsconfig.json, tsconfig.app.json, and .vscode/extensions.json" "${TMPDIR}/f17_dir" 0 "Validated 1 file\(s\): 0 error\(s\), 0 warning\(s\)"
check_case "F6: upstream .yaml.tmpl with standalone placeholder lines parses durableDir cleanly" "${TMPDIR}/f6_tmpl_good.yaml.tmpl" 0 "0 error\(s\), 0 warning\(s\)"
check_case "F6: catches secret, readyz, and :latest placed after standalone placeholder line" "${TMPDIR}/f6_tmpl_injected.yaml.tmpl" 1 "3 error\(s\), 0 warning\(s\)"
check_case "F6: broken unclosed flow mapping reports malformed YAML and :latest" "${TMPDIR}/f6_broken_flow.yaml" 1 "Malformed YAML flow mapping"
check_case "F12: /dev/shm mountPath allowed (matches upstream validate.go)" "${TMPDIR}/f12_dev_shm.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "F12: /dev, /dev/pts/0, /proc/self, /sys/fs/cgroup rejected" "${TMPDIR}/f12_bad_mounts.yaml" 1 "4 error\(s\), 0 warning\(s\)"
check_case "F12: 50k-deep JSON reports clean nesting error without traceback" "${TMPDIR}/f12_deep.json" 1 "nesting depth exceeds parser limit"
# L5/L6 (Round 6): FIFO dir skip, /dev/zero safety, alias bomb, JSONC/Helm/? key, ValidateMountPath + nested mounts, system-infra ComputeClass
mkdir -p "${TMPDIR}/l5_fifo"
cp "${TMPDIR}/f12_dev_shm.yaml" "${TMPDIR}/l5_fifo/ok.yaml"
mkfifo "${TMPDIR}/l5_fifo/pipe.yaml"

mkdir -p "${TMPDIR}/l5_zero"
ln -s /dev/zero "${TMPDIR}/l5_zero/z.yaml"

python3 - <<'PY' > "${TMPDIR}/l5_bomb.yaml"
lol = "a: &a [x,x,x,x,x,x,x,x,x]\n" + "".join("%s: &%s [*%s,*%s,*%s,*%s,*%s,*%s,*%s,*%s,*%s]\n" % ((chr(98 + i),) * 2 + (chr(97 + i),) * 9) for i in range(8))
print("apiVersion: ate.dev/v1\nkind: ActorTemplate\nmetadata:\n  atespace: lab\n  name: b\n" + lol + "containers:\n- name: a\n  image: r/a@sha256:0123456789abcdef\n  resources:\n    b: *i\nvolumes: [{name: w, durableDir: {}}]")
PY

mkdir -p "${TMPDIR}/l6_nonmanifests/templates"
printf '{\n  // markdownlint\n  "MD013": false\n}\n' > "${TMPDIR}/l6_nonmanifests/.markdownlint.json"
printf '{\n  /* spec */\n  "extends": "./tsconfig.json"\n}\n' > "${TMPDIR}/l6_nonmanifests/tsconfig.app.spec.json"
printf 'apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: {{ include "x.name" . }}\n  {{- with .Values.labels }}\n  labels:\n    {{- toYaml . | nindent 4 }}\n  {{- end }}\n' > "${TMPDIR}/l6_nonmanifests/templates/deploy.yaml"

cat > "${TMPDIR}/l6_complex_key.yaml" <<'YAML'
apiVersion: v1
kind: ConfigMap
metadata:
  name: c
data:
  ? key
  : value
YAML

cat > "${TMPDIR}/l6_mount_rules.yaml" <<'YAML'
kind: ActorTemplate
containers:
- name: a
  image: r/a@sha256:0123456789abcdef
  volumeMounts:
  - name: m1
    mountPath: /dev/
  - name: m2
    mountPath: //proc
  - name: m3
    mountPath: /data/../proc
  - name: m4
    mountPath: relative/path
  - name: m5
    mountPath: /
  - name: m6
    mountPath: /a:b
  - name: m7
    mountPath: /workspace
  - name: m8
    mountPath: /workspace/cache
volumes:
- name: w
  durableDir: {}
YAML

cat > "${TMPDIR}/l6_cc_sys_e2.yaml" <<'YAML'
apiVersion: cloud.google.com/v1
kind: ComputeClass
metadata:
  name: ate-system-infra
spec:
  priorities:
  - machineType: e2-standard-4
YAML

check_case "F12: catches next-line plain, multiline quoted, and multiline args secrets" "${TMPDIR}/f12_multiline_secrets.yaml" 1 "3 error\(s\), 0 warning\(s\)"
check_case "L5: dir scan skips FIFO pipe.yaml cleanly without hanging" "${TMPDIR}/l5_fifo" 0 "0 error\(s\), 0 warning\(s\)"
check_case "L5: dir scan skips symlink to /dev/zero cleanly" "${TMPDIR}/l5_zero" 0 "0 error\(s\), 0 warning\(s\)"
check_case "L5: direct file symlink to /dev/zero reports clean error (no OOM)" "${TMPDIR}/l5_zero/z.yaml" 1 "Not a regular file"
check_case "L5: ActorTemplate billion-laughs YAML alias bomb finishes cleanly" "${TMPDIR}/l5_bomb.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "L6: dir scan skips .markdownlint.json, tsconfig.app.spec.json, and Helm templates" "${TMPDIR}/l6_nonmanifests" 0 "0 error\(s\), 0 warning\(s\)"
check_case "L6: YAML complex mapping key '? key' parses cleanly" "${TMPDIR}/l6_complex_key.yaml" 0 "0 error\(s\), 0 warning\(s\)"
check_case "L6: catches ValidateMountPath violations and nested /workspace/cache mount" "${TMPDIR}/l6_mount_rules.yaml" 1 "7 error\(s\), 0 warning\(s\)"
check_case "L6: ComputeClass ate-system-infra exempts e2 machineType" "${TMPDIR}/l6_cc_sys_e2.yaml" 0 "0 error\(s\), 0 warning\(s\)"

echo "test_validate.sh: ${PASS} passed, ${FAIL} failed."
[ "${FAIL}" -eq 0 ]
