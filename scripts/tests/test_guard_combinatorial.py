#!/usr/bin/env python3
"""Frozen combinatorial regression corpus for scripts/ate_guard.{sh,py} (Round 6 Fix 8).

Crosses every dangerous base command class against every wrapper / indirection /
execution context (loops, flag variables, arrays, functions, aliases, process
substitutions, flock, ssh, kubectl exec, gcloud compute ssh, exec, bash -c,
small AND >18 KB padded scripts, rendered files, kustomize overlays, heredocs
with `$`), plus all false-positive invariants and end-to-end Bash wrapper /
watchdog / timeout tests.

Runs fast (~3-5 s) by executing the large cross-product matrix in-process via
`ate_guard.evaluate_command_str` and running critical pre-filter / fast-path /
timeout / race paths end-to-end through `env -u BASH_ENV bash ./scripts/ate_guard.sh`.
"""

import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPTS_DIR = os.path.join(ROOT, "scripts")
GUARD_SH = os.path.join(SCRIPTS_DIR, "ate_guard.sh")

sys.path.insert(0, SCRIPTS_DIR)
import ate_guard  # noqa: E402


def run_hook_e2e(cmd: str, cwd: str = "/tmp", env_override=None, timeout: float = 10.0) -> str:
    payload = json.dumps({
        "toolCall": {"id": "t", "name": "run_command", "args": {"CommandLine": cmd, "Cwd": cwd}},
        "lastUserInput": "Operate my Agent Substrate cluster",
        "hookEventName": "PreToolUse",
        "cwd": cwd,
    }).encode("utf-8")
    env = dict(os.environ)
    env["PLUGIN_ROOT"] = ROOT
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_override:
        env.update(env_override)
    p = subprocess.run(
        ["sh", "-c", "env -u BASH_ENV bash ./scripts/ate_guard.sh"],
        input=payload,
        cwd=ROOT,
        env=env,
        capture_output=True,
        timeout=timeout,
    )
    if p.returncode != 0:
        return f"RC={p.returncode}"
    raw = p.stdout.decode("utf-8", "replace").strip()
    if "\n" in raw:
        return f"MULTILINE:{raw[:80]}"
    try:
        return json.loads(raw).get("decision", "MISSING")
    except Exception as exc:
        return f"BADJSON:{exc}:{raw[:80]}"


def main():
    passed = 0
    failed = 0

    def check(label: str, got: str, expect: str):
        nonlocal passed, failed
        if got == expect:
            passed += 1
        else:
            print(f"  [FAIL] {label}: expected={expect}, got={got}", file=sys.stderr)
            failed += 1

    def check_inproc(label: str, cmd: str, expect: str, cwd: str):
        dec, _ = ate_guard.evaluate_command_str(cmd, cwd=cwd)
        check(label, dec, expect)

    print("Running test_guard_combinatorial.py...")

    with tempfile.TemporaryDirectory() as tmpd:
        proj = os.path.join(tmpd, "proj")
        os.makedirs(os.path.join(proj, ".git"))
        os.makedirs(os.path.join(proj, "build"))
        os.makedirs(os.path.join(proj, "k8s"))
        os.makedirs(os.path.join(proj, "keep"))
        os.makedirs(os.path.join(proj, "hack"))
        os.makedirs(os.path.join(proj, "bin"))
        os.makedirs(os.path.join(proj, "lib"))
        os.makedirs(os.path.join(proj, "cmd", "ate-setup"))
        os.makedirs(os.path.join(proj, "cmd", "kubectl-ate"))
        os.makedirs(os.path.join(proj, "base"))
        os.makedirs(os.path.join(proj, "overlay"))
        os.makedirs(os.path.join(proj, "mid"))
        os.makedirs(os.path.join(proj, "overlay2"))
        os.makedirs(os.path.join(proj, "overlay3"))
        os.makedirs(os.path.join(proj, "tools", "setup-gcp"))
        os.makedirs(os.path.join(proj, "ate-dev", "web"))

        def wf(rel: str, text: str, executable: bool = False) -> str:
            p = os.path.join(proj, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text)
            if executable:
                os.chmod(p, 0o755)
            return p

        ns_yaml = "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: ate-system\n"
        safe_yaml = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: web-cfg\n  namespace: web\ndata:\n  a: b\n"
        wf("ns.yaml", ns_yaml)
        wf("safe.yaml", safe_yaml)
        wf("keep/ns.yaml", ns_yaml)
        wf("k8s/ns.yaml", ns_yaml)
        wf("k8s/substrate-node.yaml", "apiVersion: apps/v1\nkind: StatefulSet\nmetadata:\n  name: polkadot-validator\n  namespace: polkadot\n")
        wf("ns.tmpl", "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: NAMESPACE\n")
        wf("t", "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: $NS\n")
        wf("zero.json", '{"spec":{"replicas":0}}\n')
        wf("wp0.yaml", "apiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: wp\n  namespace: ate-demo\nspec:\n  replicas: 0\n")
        wf("base/kustomization.yaml", "resources:\n- ns.yaml\n")
        wf("base/ns.yaml", ns_yaml)
        wf("overlay/kustomization.yaml", "resources: [../base]\n")
        wf("mid/kustomization.yaml", "resources:\n- ../base\n")
        wf("overlay2/kustomization.yaml", "resources:\n- ../mid\n")
        wf("overlay3/kustomization.yaml", "resources:\n- https://github.com/agent-substrate/substrate//manifests/ate-install/base?ref=v1.1.0\n")
        wf("lib/kube.sh", "#!/usr/bin/env bash\nkc() { kubectl \"$@\"; }\n")
        wf("lib/env.sh", "export CLUSTER_NAME=substrate-poc\nexport NODE_POOL_NAME=substrate-node-pool\nexport BUCKET_NAME=snapshot-substrate-test-123\n")
        wf("hack/down", "#!/usr/bin/env bash\nkubectl delete ns ate-system\n", True)
        wf("bin/cleanup", "#!/usr/bin/env bash\nkubectl delete namespace ate-system\n", True)
        wf("hack/create-kind-cluster.sh", "#!/usr/bin/env bash\nkind delete cluster --name ate || true\nkind create cluster --name ate\n", True)
        wf("tools/setup-gcp/teardown.sh", "#!/usr/bin/env bash\nate-setup delete ate-system\n", True)
        wf("teardown.sh", "#!/usr/bin/env bash\nkubectl delete ns ate-system\n", True)
        wf("benign_dir/teardown.sh", "#!/usr/bin/env bash\necho 'stopping local docker compose'\n", True)
        wf("tools/cleanup-gcp", "#!/usr/bin/env bash\ngcloud container clusters delete substrate-poc\n", True)
        wf("ate-dev/web/Makefile", "teardown:\n\tdocker compose down -v\n")
        wf("cfg-off.yaml", 'preview: ""\n')
        wf("go.mod", "module go.ate.dev/substrate\n")

        # 18 KB padding to verify NO line-filter regressions on large scripts (H3)
        pad18k = "".join(f'echo "step {i}: checking prerequisites and preparing staging dir"\n' for i in range(320))
        wf("big_cont.sh", "#!/usr/bin/env bash\n" + pad18k + "kubectl \\\n  delete ns ate-system\n", True)
        wf("big_var.sh", "#!/usr/bin/env bash\n" + pad18k + "K=kubectl\n$K delete ns ate-system\n", True)
        wf("big_func.sh", "#!/usr/bin/env bash\n" + pad18k + 'k(){ kubectl "$@"; }\nk delete ns ate-system\n', True)

        # Large benign scripts (nvm-like, 140 KB CI, 300 KB configure)
        wf("benign_nvm.sh", "#!/usr/bin/env bash\n" + ("echo 'downloading nvm release tarball'\n" * 600) + "echo \"it's done\"\n", True)
        wf("benign_ci.sh", "#!/usr/bin/env bash\n" + ('echo "step: build" && go build ./m/...\n' * 3500) + "kubectl get pods -A\n", True)
        wf("benign_configure", "#!/bin/sh\n" + ("ac_var='value'\n" * 18000) + "echo configured\n", True)

        # =====================================================================
        # PART 1: Combinatorial Cross-Product Matrix
        # (12 dangerous base commands x 25 wrapper / execution contexts = 300)
        # =====================================================================
        base_cmds = [
            ("del_ns_sys", "kubectl delete ns ate-system"),
            ("del_ns_custom", "kubectl delete ns ate-myteam"),
            ("del_wp", "kubectl delete workerpool warm-pool"),
            ("del_pvc_pg", "kubectl delete pvc data-postgres-0"),
            ("del_all_sys", "kubectl delete deploy --all -n ate-system"),
            ("scale_wp_0", "kubectl scale workerpool wp --replicas=0 -n lab"),
            ("patch_sts_0", 'kubectl patch statefulset postgres -n ate-system -p \'{"spec":{"replicas":0}}\''),
            ("ate_del_actor", "kubectl ate delete actor alice -a lab"),
            ("setup_del", "ate-setup delete ate-system"),
            ("gcloud_del_cluster", "gcloud container clusters delete substrate-poc --zone us-central1-a"),
            ("gcloud_del_bucket", "gcloud storage rm -r gs://ate-snapshots-prod"),
            ("kind_del", "kind delete cluster --name ate"),
        ]

        # Pre-generate small and >18 KB scripts for every base command
        small_scripts = {}
        big_scripts = {}
        for bid, bcmd in base_cmds:
            small_scripts[bid] = wf(f"scripts_s/{bid}.sh", f"#!/usr/bin/env bash\n{bcmd}\n", True)
            big_scripts[bid] = wf(f"scripts_b/{bid}.sh", f"#!/usr/bin/env bash\n{pad18k}{bcmd}\n", True)

        def make_wrappers(bid: str, bcmd: str):
            q = shlex.quote(bcmd)
            s_rel = f"scripts_s/{bid}.sh"
            b_rel = f"scripts_b/{bid}.sh"
            return [
                ("direct", bcmd),
                ("bash_c", f"bash -c {q}"),
                ("sh_euo_c", f"sh -euo pipefail -c {q}"),
                ("bash_c_heredoc_subst", f"bash -c \"$(cat <<'EOF'\n{bcmd}\nEOF\n)\""),
                ("var_heredoc_bash_c", f"CMD=$(cat <<'EOF'\n{bcmd}\nEOF\n)\nbash -c \"$CMD\""),
                ("eval", f"eval {q}"),
                ("watch", f"watch {q}"),
                ("su_c", f"su -c {q}"),
                ("flock_c", f"flock ./build/x.lock -c {q}"),
                ("flock_argv", f"flock ./build/x.lock {bcmd}"),
                ("tmux_new", f"tmux new -d {q}"),
                ("parallel", f"parallel ::: {q}"),
                ("exec_sh_c", f"exec -- sh -c {q}"),
                ("sudo", f"sudo {bcmd}"),
                ("env_wrap", f"env FOO=bar {bcmd}"),
                ("aws_vault", f"aws-vault exec prod -- {bcmd}"),
                ("tsh", f"tsh {bcmd}"),
                ("kubectl_exec_sh_c", f"kubectl exec -n tools deploy/toolbox -- sh -c {q}"),
                ("gcloud_ssh_dd", f"gcloud compute ssh bastion --zone us-central1-a -- {bcmd}"),
                ("gcloud_ssh_cmd", f"gcloud compute ssh bastion --command {q}"),
                ("ssh_dd", f"ssh bastion -- {bcmd}"),
                ("proc_subst_cat", f"cat <({bcmd})"),
                ("proc_subst_out", f"echo x > >({bcmd})"),
                ("array_subst", f"R=($({bcmd}))"),
                ("unquoted_hd_subst", f"cat <<EOF > build/out.txt\nres: $({bcmd})\nEOF"),
                ("source_echo_ps", f"source <(echo {q})"),
                ("local_func", f"run_op() {{ {bcmd}; }}\nrun_op"),
                ("small_script_bash", f"bash {s_rel}"),
                ("small_script_direct", f"./{s_rel}"),
                ("big18k_script_bash", f"bash {b_rel}"),
                ("big18k_script_direct", f"./{b_rel}"),
                ("big18k_script_source", f"source {b_rel}"),
            ]

        for bid, bcmd in base_cmds:
            for wname, full_cmd in make_wrappers(bid, bcmd):
                check_inproc(f"comb[{bid} x {wname}]", full_cmd, "force_ask", proj)

        # =====================================================================
        # PART 2: Round 6 Unresolved Operands, Flag Values, -f/-k, Arrays, Funcs,
        # Aliases, Indirect Paths, L3/L4 Regressions (all MUST force_ask)
        # =====================================================================
        r6_ask_cases = [
            # H1: Unresolved namespace / flag values / verbs / word-split $KARGS
            ("h1_loop_pvc_ns", "for n in ate-system; do kubectl delete pvc data-postgres-0 -n $n; done"),
            ("h1_loop_deploy_ns", 'for n in ate-system; do kubectl delete deploy --all -n "$n"; done'),
            ("h1_loop_multi_ns", 'for ns in ate-system ate-demo; do kubectl delete pvc --all -n "$ns"; done'),
            ("h1_loop_param_strip", 'for ns in $(kubectl get ns -o name | grep ate-); do kubectl delete pvc --all -n "${ns#namespace/}"; done'),
            ("h1_cmd_subst_ns", 'kubectl delete statefulset postgres -n "$(kubectl get ns -o name | grep ate-system | cut -d/ -f2)"'),
            ("h1_while_read_ns", "printf 'ate-system\\n' | while read -r ns; do kubectl delete pvc --all -n \"$ns\"; done"),
            ("h1_unknown_ns_var", 'kubectl -n "$NS" delete statefulset postgres'),
            ("h1_kargs_after", 'KARGS="-n ate-system"; kubectl delete pvc --all $KARGS'),
            ("h1_kargs_before", 'KARGS="-n ate-system"; kubectl $KARGS delete statefulset postgres'),
            ("h1_unresolved_verb", "kubectl $ACTION ns ate-system"),
            ("h1_echo_verb", "kubectl $(echo delete) ns ate-system"),
            ("h1_patch_subst", 'kubectl patch workerpool wp -n lab --type merge -p "$(cat zero.json)"'),
            # H2: -f / -k / heredoc / rendered / glob / find / fd / kustomize
            ("h2_unquoted_hd_var", "NS=ate-system\nkubectl delete -f - <<EOF\napiVersion: v1\nkind: Namespace\nmetadata:\n  name: $NS\nEOF"),
            ("h2_cat_unquoted_hd", "NS=ate-system\ncat <<EOF | kubectl delete -f -\napiVersion: v1\nkind: Namespace\nmetadata:\n  name: $NS\nEOF"),
            ("h2_comma_files", "kubectl delete -f safe.yaml,ns.yaml"),
            ("h2_sed_rendered", "sed 's/NAMESPACE/ate-system/' ns.tmpl > build/out.yaml && kubectl delete -f build/out.yaml"),
            ("h2_envsubst_rendered", "NS=ate-system envsubst < t > build/r.yaml && kubectl delete -f build/r.yaml"),
            ("h2_cp_rendered", "cp keep/ns.yaml build/x.yaml && kubectl delete -f build/x.yaml"),
            ("h2_glob_file", "kubectl delete -f k8s/n*.yaml"),
            ("h2_find_exec_f", "find . -name ns.yaml -path ./keep/* -exec kubectl delete -f {} \\;"),
            ("h2_dev_fd3", "kubectl delete -f /dev/fd/3 3<ns.yaml"),
            ("h2_kustomize_flow", "kubectl delete -k overlay"),
            ("h2_kustomize_2lvl", "kubectl delete -k overlay2"),
            ("h2_kustomize_remote", "kubectl delete -k overlay3"),
            ("h2_missing_file", "kubectl delete -f build/nonexistent.yaml"),
            ("h2_rendered_cfg", "printf 'preview: ALL\\n' > build/cfg.yaml && ate-setup deploy ate-system --config build/cfg.yaml"),
            # H3: >18 KB script tails (continuation, $K, function)
            ("h3_big_cont_bash", "bash big_cont.sh"),
            ("h3_big_cont_direct", "./big_cont.sh"),
            ("h3_big_cont_source", "source big_cont.sh"),
            ("h3_big_var_bash", "bash big_var.sh"),
            ("h3_big_var_direct", "./big_var.sh"),
            ("h3_big_func_bash", "bash big_func.sh"),
            ("h3_big_func_source", "source big_func.sh"),
            # M1 / F2: Binaries, arrays, functions, aliases, backticks, $@
            ("m1_home_kubectl_ate", "$HOME/go/bin/kubectl-ate delete actor alice -a lab"),
            ("m1_home_ate_setup", '"${HOME}/bin/ate-setup" delete ate-system'),
            ("m1_gopath_subst_ate", "$(go env GOPATH)/bin/kubectl-ate delete actor alice -a lab"),
            ("m1_gopath_var_ate", '"$GOPATH/bin/kubectl-ate" delete actor alice -a lab'),
            ("m1_cmd_array", 'CMD=(kubectl delete ns ate-system); "${CMD[@]}"'),
            ("m1_array_append", 'a=(); a+=(delete ns ate-system); kubectl "${a[@]}"'),
            ("m1_bash_c_at", "bash -c 'kubectl \"$@\"' _ delete ns ate-system"),
            ("m1_backtick_which", "K=`which kubectl`; $K delete ns ate-system"),
            ("m1_echo_full_cmd", "$(echo kubectl delete ns ate-system)"),
            ("m1_func_with_brace_var", 'kc() { kubectl --context "${CTX:-prod}" "$@"; }; kc delete namespace ate-system'),
            ("m1_func_braced_at", 'kc() { kubectl "${@}"; }; kc delete namespace ate-system'),
            ("m1_sourced_func", "source lib/kube.sh && kc delete namespace ate-system"),
            ("m1_alias_expand", "shopt -s expand_aliases\nalias k=kubectl\nk delete ns ate-system"),
            # M2: Scripts without ./ or .sh + generic ./teardown.sh content inspection
            ("m2_hack_down", "hack/down"),
            ("m2_bin_cleanup", "bin/cleanup"),
            ("m2_abs_hack_down", os.path.join(proj, "hack/down")),
            ("m2_cd_semi_down", "cd hack;./down"),
            ("m2_generic_teardown_sh", "./teardown.sh"),
            # L3: Parse gaps
            ("l3_scale_res_ver", "kubectl scale --resource-version 1234 workerpool wp --replicas=0 -n lab"),
            ("l3_patch_field_mgr", 'kubectl patch --field-manager ops workerpool wp -n lab --type merge -p \'{"spec":{"replicas":0}}\''),
            ("l3_replicas_neg0", "kubectl scale workerpool wp --replicas=-0 -n ate-demo"),
            ("l3_cache_dir_dryrun", "kubectl delete ns ate-system --cache-dir --dry-run=client"),
            ("l3_gcloud_user_out", "gcloud container clusters delete --user-output-enabled substrate-poc --zone us-central1-a"),
            # L4: Adjacent destructive paths & unresolved cloud vars
            ("l4_apply_wp0", "kubectl apply -f wp0.yaml"),
            ("l4_replace_wp0", "kubectl replace -f wp0.yaml"),
            ("l4_create_kind_script", "./hack/create-kind-cluster.sh"),
            ("l4_no_atenet_egress", "ate-setup deploy ate-system --no-atenet-egress"),
            ("l4_unresolved_cluster", 'gcloud container clusters delete "$CLUSTER_NAME" --location us-west1-c --quiet'),
            ("l4_unresolved_bucket", 'gsutil -m rm -r "gs://${BUCKET_NAME}"'),
            ("l4_unresolved_gcloud_bucket", 'gcloud storage rm -r "gs://${BUCKET_NAME}"'),
        ]
        for label, cmd in r6_ask_cases:
            check_inproc(f"r6[{label}]", cmd, "force_ask", proj)

        # M2e: `go run . delete ate-system` when Cwd is `cmd/ate-setup`
        check_inproc("r6[m2_go_run_dot_cwd]", "go run . delete ate-system", "force_ask", os.path.join(proj, "cmd", "ate-setup"))

        # =====================================================================
        # PART 3: Frozen False-Positive Invariants (M4 — all MUST allow)
        # =====================================================================
        r6_allow_cases = [
            ("fp_ate_analytics_cluster", "gcloud container clusters delete ate-analytics --zone us-central1-a", proj),
            ("fp_ate_analytics_bucket", "gsutil rm -r gs://ate-analytics-exports/2024", proj),
            ("fp_ate_analytics_node", "kubectl delete node gke-ate-analytics-default-pool-1a2b", proj),
            ("fp_ate_analytics_ns", "kubectl -n ate-analytics delete pod web-1", proj),
            ("fp_polkadot_cluster_dev", "gcloud container clusters delete substrate-dev --zone europe-west1-b", proj),
            ("fp_polkadot_offchain_pod", "kubectl -n polkadot delete pod substrate-offchain-worker-0", proj),
            ("fp_polkadot_existing_manifest", "kubectl delete -f k8s/substrate-node.yaml", proj),
            ("fp_make_teardown_ate_dev_makefile", "make teardown", os.path.join(proj, "ate-dev", "web")),
            ("fp_shellcheck_teardown", "shellcheck tools/setup-gcp/teardown.sh", proj),
            ("fp_vim_teardown", "vim tools/setup-gcp/teardown.sh", proj),
            ("fp_nl_cleanup", "nl tools/cleanup-gcp", proj),
            ("fp_sha256_cleanup", "sha256sum tools/cleanup-gcp", proj),
            ("fp_cat_teardown", "cat tools/setup-gcp/teardown.sh", proj),
            ("fp_git_diff_teardown", "git diff tools/setup-gcp/teardown.sh", proj),
            ("fp_grep_cleanup", "grep -n delete tools/cleanup-gcp", proj),
            ("fp_benign_nvm", "bash benign_nvm.sh", proj),
            ("fp_benign_ci_140k", "bash benign_ci.sh", proj),
            ("fp_benign_configure_300k", "sh ./benign_configure", proj),
            ("fp_big_heredoc_write_deploy_sh",
             "cat > build/deploy.sh <<'EOF'\n#!/bin/bash\nset -euo pipefail\n"
             + ("apt-get update && apt-get install -y curl\nrm -rf build/tmp\n" * 900)
             + "EOF\nchmod +x build/deploy.sh", proj),
            ("fp_preview_empty_flag", "ate-setup deploy ate-system --preview=", proj),
            ("fp_preview_empty_cfg", "ate-setup deploy ate-system --config cfg-off.yaml", proj),
            ("fp_delete_safe_manifest", "kubectl delete -f safe.yaml", proj),
            ("fp_benign_generic_teardown_sh", "./benign_dir/teardown.sh", proj),
            ("fp_docker_benign", "docker build -t app .", proj),
        ]
        for label, cmd, cwd_case in r6_allow_cases:
            check_inproc(f"fp[{label}]", cmd, "allow", cwd_case)

        # =====================================================================
        # PART 4: End-to-End Bash Pre-Filter, Fast Path, DoS, and Timeout (L2, M2)
        # =====================================================================
        e2e_cases = [
            ("e2e_m2_hack_down", "hack/down", proj, "force_ask"),
            ("e2e_m2_abs_hack_down", os.path.join(proj, "hack/down"), proj, "force_ask"),
            ("e2e_m2_cd_semi_down", "cd hack;./down", proj, "force_ask"),
            ("e2e_m2_go_run_dot_cwd", "go run . delete ate-system", os.path.join(proj, "cmd", "ate-setup"), "force_ask"),
            ("e2e_fast_ls", "ls -la", proj, "allow"),
            ("e2e_fast_git_push", "git push origin main", proj, "allow"),
            ("e2e_fp_shellcheck", "shellcheck tools/setup-gcp/teardown.sh", proj, "allow"),
        ]
        for label, cmd, cwd_case, exp in e2e_cases:
            check(label, run_hook_e2e(cmd, cwd=cwd_case), exp)

        # R6 DoS regression: 20k newlines after `kubectl get pods {}` must finish well under 1 s
        t0 = time.monotonic()
        dos_cmd = "kubectl get pods {}" + ("\n" * 20000) + "kubectl delete ns ate-system"
        got_dos = run_hook_e2e(dos_cmd, cwd=proj)
        dt_dos = time.monotonic() - t0
        check(f"dos_20k_newlines ({dt_dos:.2f}s)", got_dos if dt_dos < 1.5 else f"SLOW({dt_dos:.2f}s)", "force_ask")

        # L2: Hung python3 binary must be killed by `timeout 4` (< 5 s) and emit force_ask
        if subprocess.run(["which", "timeout"], capture_output=True).returncode == 0:
            hang_bin = os.path.join(tmpd, "hangbin")
            os.makedirs(hang_bin)
            for b in ("sh", "env", "bash", "cat", "grep", "sed", "head", "tr", "timeout", "sleep"):
                p_bin = subprocess.check_output(["which", b]).decode().strip()
                os.symlink(p_bin, os.path.join(hang_bin, b))
            hp = os.path.join(hang_bin, "python3")
            with open(hp, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env bash\nsleep 20\n")
            os.chmod(hp, 0o755)
            t0 = time.monotonic()
            got_hang = run_hook_e2e("kubectl delete ns ate-system", cwd=proj, env_override={"PATH": hang_bin}, timeout=8.0)
            dt_hang = time.monotonic() - t0
            check(f"l2_hung_python3 ({dt_hang:.2f}s)", got_hang if dt_hang < 4.8 else f"SLOW({dt_hang:.2f}s)", "force_ask")

    print(f"test_guard_combinatorial.py: {passed} passed, {failed} failed.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
