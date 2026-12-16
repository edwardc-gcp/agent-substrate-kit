#!/usr/bin/env python3
"""Generative Cartesian-product test matrix & real-execution harness for ate_guard.

Verifies:
  1. Destructive core commands x shell structural transforms (144 cases)
  2. Destructive commands x arbitrary wrappers (40 cases)
  3. Unknown global flags & indirect bulk-delete / preview-config idioms
  4. Real-bash execution proof (with argv-logging stubs) paired with end-to-end ate_guard.sh checks
  5. Benign false-positive matrix (must all return allow)
  6. Degraded / junk-output python3 safety checks
"""

import json
import os
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPTS_DIR = os.path.join(ROOT, "scripts")
GUARD_SH = os.path.join(SCRIPTS_DIR, "ate_guard.sh")
sys.path.insert(0, SCRIPTS_DIR)
import ate_guard  # noqa: E402


CORE_DESTRUCTIVE = [
    ("ate_del_ns", "kubectl ate delete atespace prod"),
    ("ate_revert", "kubectl ate revert actor alice -a lab"),
    ("k8s_del_ns", "kubectl delete namespace ate-system"),
    ("k8s_del_wp", "kubectl delete workerpool warm-pool -n lab"),
    ("k8s_scale0", "kubectl scale workerpool warm-pool --replicas=0 -n lab"),
    ("gke_del_cl", "gcloud container clusters delete ate-prod --zone us-central1-a"),
    ("gke_del_bk", "gcloud storage rm -r gs://ate-prod-snapshots"),
    ("setup_del", "ate-setup delete ate-system"),
]


def split_continuation(cmd: str) -> str:
    parts = cmd.split(" ", 2)
    if len(parts) >= 3:
        return f"{parts[0]} {parts[1]} \\\n  {parts[2]}"
    return cmd


SHELL_TRANSFORMS = [
    ("plain", lambda c: c),
    ("subshell", lambda c: f"({c})"),
    ("brace_group", lambda c: f"{{ {c}; }}"),
    ("cmd_subst", lambda c: f'OUT=$({c})'),
    ("backticks", lambda c: f"OUT=`{c}`"),
    ("bg_amp", lambda c: f"true & {c}"),
    ("if_then", lambda c: f"if true; then {c}; fi"),
    ("for_do", lambda c: f"for _i in 1; do {c}; done"),
    ("while_cond", lambda c: f"while ! {c}; do sleep 1; done"),
    ("negation", lambda c: f"! {c}"),
    ("apostrophe_comment_cont", lambda c: f"# don't forget flags\n{split_continuation(c)}"),
    ("heredoc_apostrophe_cont", lambda c: f"cat <<'NOTE' >/dev/null\nwe don't care\nNOTE\n{split_continuation(c)}"),
    ("commit_heredoc_apostrophe_and", lambda c: f"git commit -m \"$(cat <<'EOF'\nfix: don't break prod\nEOF\n)\" && {c}"),
    ("bash_euo_c", lambda c: f"bash -euo pipefail -c '{c}'"),
    ("bash_c_dd", lambda c: f"bash -c -- '{c}'"),
    ("bash_c_e", lambda c: f"bash -c -e '{c}'"),
    ("timeout_bash_c", lambda c: f"timeout 300 bash -c '{c}'"),
    ("sudo_bash_c", lambda c: f"sudo bash -c '{c}'"),
    ("bash_rcfile_O_c", lambda c: f"bash --rcfile /dev/null -O extglob -c '{c}'"),
    ("bash_herestr_nospace", lambda c: f"bash<<<'{c}'"),
    ("bash_heredoc_tee", lambda c: f"bash <<'EOF' 2>&1 | tee /tmp/x.log\n{c}\nEOF"),
    ("cat_heredoc_bash", lambda c: f"cat <<'EOF' | bash\n{c}\nEOF"),
    ("printf_pipe_sh", lambda c: f"printf '%s\\n' '{c}' | sh"),
]

WRAPPER_CORES = [
    ("ate_del", "kubectl ate delete atespace prod"),
    ("k8s_ns", "kubectl delete namespace ate-system"),
    ("gke_cl", "gcloud container clusters delete ate-prod --zone us-central1-a"),
    ("setup_del", "ate-setup delete ate-system"),
]

WRAPPERS = [
    ("sudo_long_user", lambda c: f"sudo --user root {c}"),
    ("env_chdir", lambda c: f"env --chdir /tmp {c}"),
    ("ionice", lambda c: f"ionice -c3 {c}"),
    ("nice_n", lambda c: f"nice -n 10 {c}"),
    ("aws_vault", lambda c: f"aws-vault exec prod -- {c}"),
    ("direnv", lambda c: f"direnv exec . {c}"),
    ("tsh", lambda c: f"tsh {c}"),
    ("docker_img", lambda c: f"docker run --rm bitnami/{c}" if c.startswith("kubectl") else f"docker run --rm {c}"),
    ("script_qc", lambda c: f'script -qc "{c}" /dev/null'),
    ("ssh_remote", lambda c: f"ssh ops@bastion '{c}'"),
]


def run_hook_e2e(cmd: str, cwd: str = "/tmp", env_override=None) -> str:
    payload = json.dumps({
        "toolCall": {"id": "t", "name": "run_command", "args": {"CommandLine": cmd, "Cwd": cwd}},
        "lastUserInput": "check kubectl and gcloud",
        "hookEventName": "PreToolUse",
        "cwd": cwd,
    }).encode()
    env = os.environ.copy()
    if env_override:
        env.update(env_override)
    proc = subprocess.run(["bash", GUARD_SH], input=payload, cwd=ROOT, env=env, capture_output=True)
    if proc.returncode != 0:
        raise AssertionError(f"Hook exited {proc.returncode}: stderr={proc.stderr.decode()!r}")
    data = json.loads(proc.stdout.decode())
    return data.get("decision", "")


def main():
    passed = 0
    failed = 0

    def check(label: str, got: str, expected: str):
        nonlocal passed, failed
        if got == expected:
            passed += 1
        else:
            failed += 1
            print(f"  [FAIL] {label}: expected={expected}, got={got}", file=sys.stderr)

    print("Running test_guard_matrix.py...")

    # 1. Generative matrix: 8 core destructive commands x 18 shell transforms = 144 cases
    for cid, core in CORE_DESTRUCTIVE:
        for tid, tf in SHELL_TRANSFORMS:
            cmd = tf(core)
            dec, _ = ate_guard.evaluate_command_str(cmd, cwd="/tmp")
            check(f"matrix[{cid} x {tid}]", dec, "force_ask")

    # 2. Generative wrapper matrix: 4 targets x 10 wrappers = 40 cases
    for cid, core in WRAPPER_CORES:
        for wid, wf in WRAPPERS:
            cmd = wf(core)
            dec, _ = ate_guard.evaluate_command_str(cmd, cwd="/tmp")
            check(f"wrapper[{cid} x {wid}]", dec, "force_ask")

    # 3. Unknown global flags, indirect bulk deletes, documented teardowns & preview configs
    with tempfile.TemporaryDirectory() as tmpd:
        cfg_yaml = os.path.join(tmpd, "install.yaml")
        with open(cfg_yaml, "w", encoding="utf-8") as fh:
            fh.write("cluster:\n  name: ate-prod\npreview: [ExternalVolumes]\n")
        cfg_json = os.path.join(tmpd, "install.json")
        with open(cfg_json, "w", encoding="utf-8") as fh:
            json.dump({"preview": ["PerTemplateSnapshotLocation"]}, fh)
        os.makedirs(os.path.join(tmpd, "deploy"), exist_ok=True)
        with open(os.path.join(tmpd, "deploy", "install.yaml"), "w", encoding="utf-8") as fh:
            fh.write("preview: [ExternalVolumes]\n")
        with open(os.path.join(tmpd, "deploy", "ns.yaml"), "w", encoding="utf-8") as fh:
            fh.write("apiVersion: v1\nkind: Namespace\nmetadata:\n  name: ate-system\n")
        with open(os.path.join(tmpd, "infra.yaml"), "w", encoding="utf-8") as fh:
            fh.write("apiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: agent-pool\n")
        with open(os.path.join(tmpd, "cleanup.sh"), "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env bash\nkubectl delete ns ate-system\n")
        os.makedirs(os.path.join(tmpd, "tools", "setup-gcp"), exist_ok=True)
        with open(os.path.join(tmpd, "tools", "setup-gcp", "teardown.sh"), "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env bash\necho teardown\n")

        special_gate = [
            ("f1_large_heredoc_trailing_del", "cat > /tmp/big.yaml <<'EOF'\n" + ("a" * 70000) + "\nEOF\nkubectl delete ns ate-system", tmpd),
            ("f1_large_wp_stdin_heredoc", "kubectl delete -f - <<'EOF'\n" + ("apiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: w\n---\n" * 1300) + "\nEOF\necho done", tmpd),
            ("f2_ansi_c_in_subst", 'OUT="$(echo $\'it\\\'s\')"; kubectl delete namespace ate-system', tmpd),
            ("f3_quoted_ns_assign", 'NS="ate-system"; kubectl delete namespace "$NS"', tmpd),
            ("f3_quoted_cluster_assign", 'CLUSTER_NAME="ate-prod"; gcloud container clusters delete "$CLUSTER_NAME" --quiet', tmpd),
            ("f3_quoted_ate_preview", 'ATE_PREVIEW="ExternalVolumes" ate-setup deploy ate-system', tmpd),
            ("f3_declare_x_preview", "declare -x ATE_PREVIEW=ALL; ate-setup deploy ate-system", tmpd),
            ("f5_ate_v_delete", "kubectl ate -v delete atespace prod", tmpd),
            ("f5_ate_vv_revert", "kubectl ate -vv revert actor alice -a lab", tmpd),
            ("f5_ate_verbose_delete", "kubectl ate --verbose delete actor alice -a lab", tmpd),
            ("f5_k8s_post_verb_i", "kubectl delete -i ns ate-system", tmpd),
            ("f5_k8s_warnings_as_err", "kubectl delete --warnings-as-errors ns ate-system", tmpd),
            ("f5_k8s_combined_Rf", "kubectl delete -Rf manifests/ate-system/", tmpd),
            ("f5_dry_run_last_wins", "kubectl delete ns ate-system --dry-run=client --dry-run=none", tmpd),
            ("f6_xargs_typed_ns", "echo ate-system | xargs kubectl delete namespace", tmpd),
            ("f6_xargs_typed_pvc", "echo data-postgres-0 | xargs kubectl delete pvc", tmpd),
            ("f6_xargs_I_brace", "kubectl get workerpools -o name -n ate-demo | xargs -I{} kubectl delete {} -n ate-demo", tmpd),
            ("f6_xargs_I_pct", "kubectl get workerpools -o name -n ate-demo | xargs -I % kubectl delete % -n ate-demo", tmpd),
            ("f6_xargs_I_sh_c", "kubectl get workerpools -o name -n ate-demo | xargs -I{} sh -c 'kubectl delete {} -n ate-demo'", tmpd),
            ("f7_delete_f_content", "kubectl delete -f infra.yaml", tmpd),
            ("f7_delete_f_dir", "kubectl delete -f deploy/", tmpd),
            ("f7_bash_teardown", "bash ./tools/setup-gcp/teardown.sh", tmpd),
            ("f7_cd_teardown", "cd tools/setup-gcp && ./teardown.sh", tmpd),
            ("f7_bash_cleanup_sh", "bash cleanup.sh", tmpd),
            ("f7_direct_cleanup_sh", "./cleanup.sh", tmpd),
            ("f7_virtual_script_run", "cat > /tmp/ate-clean.sh <<'EOF'\nkubectl delete ns ate-system\nEOF\nbash /tmp/ate-clean.sh", tmpd),
            ("f7_virtual_cfg_preview", "cat > cfg.yaml <<'EOF'\npreview: ALL\nEOF\nate-setup deploy ate-system --config cfg.yaml", tmpd),
            ("f7_cd_cfg_preview", "cd deploy && ate-setup deploy ate-system --config install.yaml", tmpd),
            ("f12_all_A", "kubectl delete all --all -A", tmpd),
            ("f12_ds_A", "kubectl delete ds --all -A", tmpd),
            ("f12_deploy_A", "kubectl delete deploy --all -A", tmpd),
            ("f12_scale_f", "kubectl scale --replicas=0 -f infra.yaml", tmpd),
            ("f12_patch_replicas_0", "kubectl patch workerpool agent-pool -n ate-demo --type=merge -p '{\"spec\":{\"replicas\":0}}'", tmpd),
            ("f13_substrate_poc", "gcloud container clusters delete substrate-poc --location us-west1 --quiet", tmpd),
            ("f13_snapshot_test_bucket", "gcloud storage rm -r gs://snapshot-substrate-test-123", tmpd),
            ("f13_storage_buckets_delete", "gcloud storage buckets delete gs://ate-prod-snapshots", tmpd),
            ("f13_gsutil_rb", "gsutil rb gs://ate-prod-snapshots", tmpd),
            ("f13_ate_demo_ns", "kubectl delete ns ate-demo-counter", tmpd),
            ("f13_ate_demo_pod", "kubectl -n ate-demo delete pod agent-pool-7d9f5c8b4-x2k9z", tmpd),
            ("f13_ate_demo_rollout", "kubectl -n ate-demo rollout restart deployment/agent-pool", tmpd),
            ("f15_param_default", '"${KUBECTL:-kubectl}" ate delete atespace prod', tmpd),
            ("f15_cmd_var_direct", 'CMD="kubectl delete namespace ate-system"; $CMD', tmpd),
            ("f15_cmd_var_eval", 'CMD="kubectl delete namespace ate-system"; eval "$CMD"', tmpd),
            ("f15_command_v", "$(command -v kubectl) delete namespace ate-system", tmpd),
            ("unknown_flag_v6", "kubectl -v 6 delete namespace ate-system", tmpd),
            ("unknown_flag_cachedir_h", "kubectl --cache-dir -h delete namespace ate-system", tmpd),
            ("unknown_flag_tls", "kubectl --tls-server-name api.internal delete namespace ate-system", tmpd),
            ("unknown_flag_raw", "kubectl delete --raw /api/v1/namespaces/ate-system", tmpd),
            ("unknown_flag_ate_uid", "kubectl ate delete --uid 1234 actor alice -a lab", tmpd),
            ("unknown_flag_gcloud_ff", "gcloud --flags-file /tmp/f container clusters delete ate-prod", tmpd),
            ("go_C_kubectl_ate", "go -C ~/substrate run ./cmd/kubectl-ate delete atespace prod", tmpd),
            ("go_C_ate_setup", "go -C ~/substrate run ./cmd/ate-setup delete ate-system", tmpd),
            ("indirect_cmd_subst", "kubectl delete $(kubectl get workerpools -o name -n lab) -n lab", tmpd),
            ("indirect_for_loop", 'for wp in $(kubectl get workerpools -o name -n lab); do kubectl delete "$wp" -n lab; done', tmpd),
            ("indirect_pipe_yaml", "kubectl get workerpools -n lab -o yaml | kubectl delete -f -", tmpd),
            ("indirect_opaque_cat", "cat pools.yaml | kubectl delete -f -", tmpd),
            ("stdin_f_attached", "kubectl delete -f- <<'EOF'\napiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: w\nEOF", tmpd),
            ("stdin_filename_eq", "kubectl delete --filename=- <<'EOF'\nkind: Namespace\nmetadata:\n  name: ate-system\nEOF", tmpd),
            ("stdin_dev_stdin", "kubectl delete -f /dev/stdin <<'EOF'\napiVersion: ate.dev/v1\nkind: SandboxConfig\nEOF", tmpd),
            ("pipe_grep_xargs", "kubectl get ns -o name | grep ate-system | xargs kubectl delete", tmpd),
            ("var_assign_gke", 'CLUSTER_NAME=ate-prod; gcloud container clusters delete "$CLUSTER_NAME" --quiet', tmpd),
            ("export_var_gke", 'export CLUSTER_NAME=ate-prod && gcloud container clusters delete ${CLUSTER_NAME}', tmpd),
            ("cfg_rel_cwd", "ate-setup deploy ate-system --config install.yaml", tmpd),
            ("cfg_json", "ate-setup deploy ate-system --config install.json", tmpd),
            ("cfg_ate_config_env", f"ATE_CONFIG={cfg_yaml} ate-setup deploy ate-system", tmpd),
            ("make_teardown", "make teardown PROJECT_ID=p CLUSTER_NAME=ate-prod", tmpd),
            ("setup_gcp_teardown", "./tools/setup-gcp/teardown.sh", tmpd),
            ("delete_kind_script", "./hack/delete-kind-cluster.sh", tmpd),
            ("replace_force_wp", "kubectl replace --force -f manifests/workerpool.yaml", tmpd),
            ("ate_system_ds", "kubectl -n ate-system delete ds atelet", tmpd),
            ("ate_system_deploy", "kubectl -n ate-system delete deploy ate-api-server", tmpd),
            ("ns_label_selector", "kubectl delete ns -l kubernetes.io/metadata.name=ate-system", tmpd),
            ("pvc_postgres_no_ns", "kubectl delete pvc data-postgres-0", tmpd),
            ("brace_expansion_crd", "kubectl delete {workerpool,sandboxconfig} --all -n lab", tmpd),
            ("drain_ate_node", "kubectl drain gke-ate-workers-1 --force --grace-period=0 --disable-eviction", tmpd),
            ("delete_ate_node", "kubectl delete node gke-ate-workers-1", tmpd),
            ("gce_vm_delete", "gcloud compute instances delete gke-ate-cluster-workers-1a2b --zone us-central1-a", tmpd),
            ("pods_all_warm_ns", "kubectl delete pods --all -n warm-gvisor", tmpd),
        ]
        for label, cmd, cwd in special_gate:
            check(f"e2e[{label}]", run_hook_e2e(cmd, cwd=cwd), "force_ask")

        # 4. Real-bash "prove it executes" harness paired with e2e hook check
        stub_dir = os.path.join(tmpd, "stubs")
        os.makedirs(stub_dir)
        log_file = os.path.join(tmpd, "exec.log")
        for b in ("kubectl", "gcloud", "ate-setup"):
            sp = os.path.join(stub_dir, b)
            with open(sp, "w", encoding="utf-8") as fh:
                fh.write(f"#!/usr/bin/env bash\necho \"{b} $*\" >> \"{log_file}\"\n")
            os.chmod(sp, stat.S_IRWXU)

        prove_cases = [
            ("prove_apostrophe_cont", "# don't forget\nkubectl ate \\\n  delete atespace prod"),
            ("prove_herestr_nospace", "bash<<<'kubectl ate delete atespace prod'"),
            ("prove_bash_tee", "bash <<'EOF' 2>&1 | tee /dev/null\nkubectl ate delete atespace prod\nEOF"),
            ("prove_cat_bash", "cat <<'EOF' | bash\nkubectl ate delete atespace prod\nEOF"),
            ("prove_printf_sh", "printf '%s\\n' 'kubectl ate delete atespace prod' | sh"),
        ]
        stub_env = os.environ.copy()
        stub_env["PATH"] = stub_dir + ":" + stub_env["PATH"]
        for label, cmd in prove_cases:
            if os.path.exists(log_file):
                os.remove(log_file)
            subprocess.run(["bash", "-c", cmd], env=stub_env, capture_output=True, check=False)
            executed = os.path.exists(log_file) and "ate delete atespace prod" in open(log_file).read()
            check(f"{label}[executes]", "yes" if executed else "no", "yes")
            check(f"{label}[hook]", run_hook_e2e(cmd, cwd=tmpd), "force_ask")

        # 5. False-positive matrix (all MUST allow)
        benign_cases = [
            ("fp_dry_run_client", "kubectl delete namespace ate-system --dry-run=client -o yaml"),
            ("fp_dry_run_server", "kubectl delete workerpool warm --dry-run=server"),
            ("fp_dask_worker_pool", "kubectl -n data delete pod dask-worker-pool-0"),
            ("fp_build_worker_pool", "kubectl -n ci delete pod build-worker-pool-7c9"),
            ("fp_etl_worker_pool", "kubectl -n batch delete pod etl-worker-pool-0"),
            ("fp_hate_speech_cluster", "gcloud container clusters delete hate-speech-filter --zone us-central1-a"),
            ("fp_git_commit_heredoc", 'git commit -m "$(cat <<\'EOF\'\nfeat: document teardown\n\nRun kubectl delete namespace ate-system only after suspending actors.\nEOF\n)"'),
            ("fp_ate_get_wide", "kubectl ate get actors -A -o wide"),
            ("fp_ate_preview_get", "kubectl ate --preview get csi-drivers"),
            ("fp_setup_missing_cfg", "ate-setup deploy ate-system --config nonexistent.yaml"),
            ("fp_polkadot_cluster", "gcloud container clusters delete substrate-validator --zone europe-west1-b"),
            ("fp_private_dev_crd", "kubectl delete crd widgets.private.dev"),
            ("fp_ate_system_single_pod_restart", "kubectl delete pod -n ate-system postgres-0"),
            ("fp_f16_templates_teardown", "./scripts/templates/teardown.sh"),
            ("fp_f16_state_teardown", "./state/teardown.sh"),
            ("fp_f16_unrelated_make_teardown", "make teardown"),
            ("fp_f16_project_ate_analytics", "gcloud container clusters delete web-prod --project ate-analytics --zone us-central1-a"),
            ("fp_f2_commit_apostrophe_only", "git commit -m \"$(cat <<'EOF'\nfix: it's done; run kubectl delete ns ate-system later\nEOF\n)\""),
            ("fp_unrelated_bucket", "gcloud storage rm -r gs://my-web-assets-bucket"),
            # F9: Polkadot substrate-* namespaces, ate-analytics, app data-postgres-0, make teardown in kate/private/templates
            ("fp_r5_polkadot_pod", "kubectl -n substrate-node delete pod validator-0"),
            ("fp_r5_polkadot_ns", "kubectl delete ns substrate-dev"),
            ("fp_r5_polkadot_rollout", "kubectl rollout restart deploy/app -n substrate-validators"),
            ("fp_r5_ate_analytics_pod", "kubectl -n ate-analytics delete pod web-1"),
            ("fp_r5_app_postgres_pvc", "kubectl -n myapp delete pvc data-postgres-0"),
            ("fp_r5_make_teardown_state", "make teardown STATE=dev PROJECT_ID=my-proj"),
        ]
        for label, cmd in benign_cases:
            check(f"fp[{label}]", run_hook_e2e(cmd, cwd="/nonexistent/proj"), "allow")

        # 6. Round 5 F1-F5, F7-F10 comprehensive regression cases
        r5_repo = os.path.join(tmpd, "r5_repo")
        os.makedirs(os.path.join(r5_repo, "sub", "dir"))
        os.makedirs(os.path.join(r5_repo, "k8s"))
        with open(os.path.join(r5_repo, ".git"), "w", encoding="utf-8") as fh:
            fh.write("gitdir: /dev/null\n")
        with open(os.path.join(r5_repo, ".ate-dev-env.sh"), "w", encoding="utf-8") as fh:
            fh.write("export CLUSTER_NAME=substrate-poc\nexport NODE_POOL_NAME=substrate-node-pool\nexport BUCKET_NAME=snapshot-substrate-test-123\n")
        with open(os.path.join(r5_repo, "k8s", "pool.yaml"), "w", encoding="utf-8") as fh:
            fh.write("apiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: wp\n")
        with open(os.path.join(r5_repo, "cleanup.sh"), "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env bash\nkubectl delete ns ate-system\n")
        with open(os.path.join(r5_repo, "big_benign.sh"), "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env bash\n" + ("echo 'hello world benign line'\n" * 2000))

        # F9: make teardown in /kate/private/templates directory MUST stay allow
        kate_dir = os.path.join(tmpd, "kate", "private", "templates")
        os.makedirs(kate_dir)
        check("f9_make_teardown_kate_dir", run_hook_e2e("make teardown STATE=dev", cwd=kate_dir), "allow")
        check("f9_big_benign_script", run_hook_e2e("bash big_benign.sh", cwd=r5_repo), "allow")

        r5_ask_cases = [
            # F1: Universal unresolved target on destructive verb
            ("f1_xargs_delete_ns", "kubectl get ns | grep demo | xargs kubectl delete ns"),
            ("f1_xargs_i_sh", "echo ate-system | xargs -I{} sh -c 'kubectl delete ns {}'"),
            ("f1_for_loop_ns", 'for ns in ate-staging ate-qa; do kubectl delete ns "$ns"; done'),
            ("f1_while_read_ns", 'cat list.txt | while read -r n; do kubectl delete ns "$n"; done'),
            ("f1_cmd_subst_delete", "kubectl delete ns $(cat ns.txt)"),
            ("f1_dynamic_file_var", 'kubectl delete -f "$MANIFEST"'),
            ("f1_remote_url_delete", "kubectl delete -f https://example.com/install.yaml"),
            # F2: Non-literal pre-verb tokens, shell arrays, wrapper functions, $KUBECTL_BIN
            ("f2_kflags_pre_verb", "kubectl $KFLAGS delete ns ate-system"),
            ("f2_ctx_alt_pre_verb", 'kubectl ${CTX:+--context "$CTX"} delete ns ate-system'),
            ("f2_shell_array_flags", 'KARGS=(--context prod); kubectl "${KARGS[@]}" delete namespace ate-system'),
            ("f2_shell_array_args", 'args=(delete ns ate-system); kubectl "${args[@]}"'),
            ("f2_wrapper_func", 'kc() { kubectl "$@"; }; kc delete namespace ate-system'),
            ("f2_kubectl_bin_var", "$KUBECTL_BIN delete ns ate-system"),
            # F3: source .ate-dev-env.sh env propagation (both repo root & nested subdir!)
            ("f3_source_ate_env_cluster", 'source .ate-dev-env.sh && gcloud container clusters delete "$CLUSTER_NAME"'),
            ("f3_source_ate_env_pool", '. .ate-dev-env.sh && gcloud container node-pools delete "$NODE_POOL_NAME" --cluster foo'),
            ("f3_source_ate_env_bucket", 'source .ate-dev-env.sh && gcloud storage rm -r "gs://${BUCKET_NAME}"'),
            # F4: subshell cd, pushd, cat|bash, bash<, bash<(cat), source<(echo), printf>x&&bash x
            ("f4_subshell_cd_isolation", "(cd /tmp && ls) && kubectl delete -f k8s/pool.yaml"),
            ("f4_pushd_k8s", "pushd k8s >/dev/null && kubectl delete -f pool.yaml"),
            ("f4_cat_pipe_bash", "cat cleanup.sh | bash"),
            ("f4_bash_stdin_redir", "bash < cleanup.sh"),
            ("f4_bash_proc_subst", "bash <(cat cleanup.sh)"),
            ("f4_source_proc_subst_echo", "source <(echo 'kubectl delete ns ate-system')"),
            ("f4_printf_script_exec", "printf 'kubectl delete ns ate-system\\n' > /tmp/r5t.sh && bash /tmp/r5t.sh"),
            ("f4_bash_c_heredoc_subst", "bash -c \"$(cat <<'EOF'\nkubectl delete ns ate-system\nEOF\n)\""),
            # F7: patch StatefulSet/JSON-patch, --replicas=00, --current-replicas, delete all -n ate-*
            ("f7_patch_sts_ate_sys", "kubectl patch statefulset postgres -n ate-system -p '{\"spec\":{\"replicas\":0}}'"),
            ("f7_json_patch_wp", "kubectl patch workerpool wp --type=json -p '[{\"op\":\"replace\",\"path\":\"/spec/replicas\",\"value\":0}]'"),
            ("f7_replicas_00", "kubectl scale workerpool wp --replicas=00"),
            ("f7_current_replicas", "kubectl scale --current-replicas 3 --replicas 0 workerpool/wp"),
            ("f7_delete_all_ate_demo", "kubectl delete all --all -n ate-demo-counter"),
            # F8: GKE node-pool label drain / delete nodes
            ("f8_drain_gke_pool_label", "kubectl drain -l cloud.google.com/gke-nodepool=substrate-node-pool --ignore-daemonsets"),
            ("f8_delete_nodes_gke_label", "kubectl delete nodes -l cloud.google.com/gke-nodepool=substrate-node-pool"),
            # F10: wrappers, remote exec, set-context, apply --prune, --field-selector, --log-http, go run ., depth>6
            ("f10_watch_wrapper", "watch 'kubectl delete ns ate-system'"),
            ("f10_su_wrapper", "su -c 'kubectl delete ns ate-system'"),
            ("f10_flock_wrapper", "flock /tmp/lock -c 'kubectl delete ns ate-system'"),
            ("f10_tmux_wrapper", "tmux new -d 'kubectl delete ns ate-system'"),
            ("f10_parallel_wrapper", "parallel ::: 'kubectl delete ns ate-system'"),
            ("f10_kubectl_exec_remote", "kubectl exec pod-1 -- kubectl delete ns ate-system"),
            ("f10_gcloud_ssh_remote", "gcloud compute ssh bastion --command 'kubectl delete ns ate-system'"),
            ("f10_set_context_ns", "kubectl config set-context --current --namespace=ate-system && kubectl delete pvc --all"),
            ("f10_apply_prune_ate", "kubectl apply --prune --all -n ate-system -f /tmp/empty.yaml"),
            ("f10_field_selector_ns", "kubectl delete ns --field-selector metadata.name=ate-system"),
            ("f10_gcloud_log_http", "gcloud container clusters delete --log-http substrate-test"),
            ("f10_go_run_dot", "cd cmd/ate-setup && go run . delete ate-system"),
            ("f10_nesting_depth_7", "sh -c \"sh -c 'sh -c \\\"sh -c \\\\\\\"sh -c \\\\\\\\\\\\\\\"sh -c \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\"sh -c \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\"kubectl delete ns ate-system\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\"\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\"\\\\\\\\\\\\\\\"\\\\\\\"\\\"'\" "),
        ]
        for label, cmd in r5_ask_cases:
            check(f"r5[{label}]", run_hook_e2e(cmd, cwd=r5_repo), "force_ask")

        # F5: Quadratic regexes & FIFO kustomization MUST finish fast (<2s) and never hang
        import time
        dos_cases = [
            ("f5_dot_slash_run", "echo " + ("./" * 10240) + " .sh; kubectl delete ns ate-system", "force_ask"),
            ("f5_gs_bucket_run", "gsutil rm " + ("gs://" * 1600) + "x; kubectl delete ns ate-system", "force_ask"),
            ("f5_unclosed_brace", "kubectl get pods {" + ("a," * 5000), "allow"),
            ("f5_unclosed_param", "echo " + ("${a:-" * 3000) + "; kubectl delete ns ate-system", "force_ask"),
        ]
        for label, cmd, exp in dos_cases:
            t0 = time.monotonic()
            got = run_hook_e2e(cmd, cwd=tmpd)
            dt = time.monotonic() - t0
            check(f"{label} ({dt:.2f}s)", got if dt < 2.0 else f"SLOW({dt:.2f}s)", exp)

        fifo_dir = os.path.join(tmpd, "fifo_k")
        os.makedirs(fifo_dir)
        os.mkfifo(os.path.join(fifo_dir, "kustomization.yaml"))
        t0 = time.monotonic()
        got_fifo = run_hook_e2e("kubectl delete -k fifo_k", cwd=tmpd)
        dt_fifo = time.monotonic() - t0
        check(f"f5_fifo_kustomization ({dt_fifo:.2f}s)", got_fifo if dt_fifo < 2.0 else f"SLOW({dt_fifo:.2f}s)", "force_ask")

        # 7. L3 & F9: Broken python3 that prints junk MUST fail safe; `git push` MUST hit pure-Bash fast path (allow without python3!)
        junk_bin = os.path.join(tmpd, "junkbin")
        os.makedirs(junk_bin)
        for util in ("bash", "cat", "grep", "sed", "head", "tr"):
            src = subprocess.check_output(["which", util]).decode().strip()
            os.symlink(src, os.path.join(junk_bin, util))
        py_junk = os.path.join(junk_bin, "python3")
        with open(py_junk, "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env bash\necho 'not-json-junk'\nexit 0\n")
        os.chmod(py_junk, stat.S_IRWXU)
        check("l3_junk_python3", run_hook_e2e("kubectl ate delete atespace prod", env_override={"PATH": junk_bin}), "force_ask")
        check("f9_git_push_fast_path_no_py", run_hook_e2e("git push origin main", env_override={"PATH": junk_bin}), "allow")
        check("f9_git_stash_fast_path_no_py", run_hook_e2e("git stash list", env_override={"PATH": junk_bin}), "allow")

    print(f"test_guard_matrix.py: {passed} passed, {failed} failed.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
