"""Agent Substrate / GKE / Kubernetes domain safety rules (table-driven).

Edit this file when Agent Substrate (`ate.dev`) adds new CLI verbs, flags, CRDs,
or GKE constraints. All shell lexing and wrapper expansion live in `guard/shell.py`.
"""

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from guard.files import (
    config_file_enables_preview,
    expand_array_tokens,
    expand_braces_simple,
    expand_vars_in_str,
    normalize_stdin_file,
    read_ref_content,
    resolve_path,
)

Decision = Optional[Tuple[str, str]]

TARGET_BINARIES = {"kubectl", "kubectl-ate", "gcloud", "gsutil", "ate-setup", "cleanup-gcp", "kind"}
SCRIPT_TARGETS = {"cleanup-gcp", "teardown.sh", "delete-kind-cluster.sh", "create-kind-cluster.sh"}

# Substrate name/resource matchers (excludes Polkadot `substrate-*` and unrelated `ate-analytics*`)
SUBSTRATE_GKE_HINT_RE = re.compile(
    r"(^|[^a-z0-9])(ate|agent-substrate|substrate-(?:gke|prod|test|poc|cluster|pool|worker|node-pool|microvm|gvisor|demo|lab))([^a-z0-9]|$)",
    re.IGNORECASE,
)
SUBSTRATE_BUCKET_NAME_RE = re.compile(
    r"(?:(^|[^a-z0-9])ate([^a-z0-9]|$)|agent-substrate|ate-snapshot|substrate-snapshot|snapshot-substrate|substrate-test|substrate-poc|ate-prod|ate-dev|ate-lab|ate-demo)",
    re.IGNORECASE,
)
SYSTEM_POOL_RE = re.compile(r"(ate-postgres|ate-system-infra|postgres-pool|system-infra)", re.IGNORECASE)
WORKER_POD_RE = re.compile(
    r"(^|[^a-z0-9])(ateworker|warm-gvisor|warm-microvm|ate-[a-z0-9-]*worker|substrate-(?:gke|ate|pool|warm|agent|sandbox|microvm|gvisor)[a-z0-9-]*worker)([^a-z0-9]|$)",
    re.IGNORECASE,
)
ATE_NS_RE = re.compile(
    r"^(?!ate-analytics(?:$|-))(?:ate-[a-z0-9-]+|warm-gvisor(?:-[a-z0-9-]+)?|warm-microvm(?:-[a-z0-9-]+)?)$",
    re.IGNORECASE,
)
SUBSTRATE_FILE_RE = re.compile(
    r"(^|[/._*? -])(workerpools?|sandboxconfigs?|ate-system|ate-install|agent-substrate|substrate-(?:overlay|gke|k8s|system|pool|worker|demo|lab|poc|test))([/._*? -]|$)",
    re.IGNORECASE,
)
TEARDOWN_SCRIPT_PATH_RE = re.compile(
    r"(?:^|/)(?:setup-gcp/teardown\.sh|(?:agent-substrate|substrate-(?:gke|prod|dev|test|poc)|ate-(?:setup|system|prod|demo))/teardown\.sh|cleanup-gcp|delete-kind-cluster\.sh|create-kind-cluster\.sh)$",
    re.IGNORECASE,
)
MAKE_TEARDOWN_HINT_RE = re.compile(
    r"(?:^|[^a-z0-9])(substrate-(?:gke|prod|dev|test|poc|cluster|demo|lab)|agent-substrate|ate-setup|cleanup-gcp|ate-system|ate-prod|ate-dev|ate-test|ate-demo|ate-lab|ate-cluster|ate-snapshots?|snapshot-substrate)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)
ATE_CRD_GROUP_RE = re.compile(r"(^|[./])ate\.dev$", re.IGNORECASE)
INDIRECT_SUBSTRATE_HINT_RE = re.compile(
    r"(?:\b(?:workerpool|workerpools|sandboxconfig|sandboxconfigs|ate-system|ate-demo(?:-[a-z0-9-]+)?|ate-agents|ate-prod|ate-lab|ate-dev|ate-staging|ate-postgres|data-postgres|atelet|ate-api-server|atenet)\b|ate\.dev|\bate-(?!analytics\b))",
    re.IGNORECASE,
)

KUBECTL_VERBS = {
    "ate", "delete", "get", "apply", "create", "patch", "replace", "scale", "drain",
    "describe", "logs", "exec", "top", "run", "edit", "label", "annotate", "cordon",
    "uncordon", "taint", "rollout", "auth", "config", "api-resources", "api-versions",
    "version", "proxy", "port-forward", "cp", "wait", "diff", "explain", "kustomize",
    "cluster-info", "debug", "attach", "expose", "set", "autoscale", "certificate", "events",
}
KUBECTL_READONLY_VERBS = {
    "get", "describe", "logs", "top", "version", "api-resources", "api-versions",
    "explain", "cluster-info", "events", "diff", "wait",
}
KUBECTL_BOOL_FLAGS = {
    "-A", "--all", "--all-namespaces", "--force", "--ignore-not-found", "--now",
    "--insecure-skip-tls-verify", "--disable-compression", "--match-server-version",
    "-R", "--recursive", "--ignore-daemonsets", "--delete-emptydir-data", "--delete-local-data",
    "--disable-eviction", "--preview", "--trace", "--watch", "-w", "--no-headers",
    "--show-labels", "--show-kind", "--wait", "--cascade", "-h", "--help", "--version",
    "--dry-run", "--validate", "--prune", "--record", "--save-config",
    "-i", "--interactive", "--warnings-as-errors", "--current", "--show-managed-fields",
}
KUBECTL_GLOBAL_VAL_FLAGS = {
    "-v", "--v", "--context", "--kubeconfig", "--cluster", "--user", "--as",
    "--as-group", "--as-uid", "-s", "--server", "--cache-dir", "--tls-server-name",
    "--request-timeout", "--token", "--certificate-authority", "--client-certificate",
    "--client-key", "--impersonate", "--impersonate-group", "--impersonate-uid",
    "-n", "--namespace", "--profile", "--profile-output", "--kuberc", "--proxy-url",
}
KUBECTL_POST_VERB_VAL_FLAGS = KUBECTL_GLOBAL_VAL_FLAGS | {
    "-f", "--filename", "-k", "--kustomize", "-l", "--selector", "-o", "--output",
    "--raw", "--replicas", "--current-replicas", "--type", "-p", "--patch", "--patch-file",
    "--timeout", "--grace-period", "--field-selector", "--dry-run", "--cascade",
    "--sort-by", "--chunk-size", "--subresource", "--resource-version", "--field-manager",
    "--field-validation", "--output-version", "--template", "--prune-allowlist",
}
ATE_VAL_FLAGS = {
    "-a", "--atespace", "--kubeconfig", "--context", "--endpoint", "--token-file",
    "-o", "--output", "--uid", "--template", "--tag", "--mode", "--scope", "--source",
    "--name", "--secret-namespace", "--key-id", "--sandbox-class", "-n", "--namespace",
    "-l", "--selector", "-f", "--filename", "--timeout", "--request-timeout",
    "--as", "--as-group", "--as-uid", "-s", "--server", "--cluster", "--user",
}
GCLOUD_TOP_VERBS = {
    "alpha", "beta", "container", "storage", "compute", "config", "auth", "iam",
    "projects", "services", "artifacts", "builds", "logging", "monitoring", "sql", "run",
}
GCLOUD_BOOL_FLAGS = {
    "-q", "--quiet", "--spot", "--preemptible", "--enable-nested-virtualization",
    "--enable-autoscaling", "--async", "--no-user-output-enabled", "--user-output-enabled",
    "-r", "-R", "--recursive", "--all-versions", "-a", "--continue-on-error",
    "--delete-repository", "--log-http", "-h", "--help", "--version",
}
ATE_DELETE_RESOURCES = {
    "atespace", "atespaces", "actor-template", "actor-templates",
    "tag", "tags", "actor", "actors", "access-policy", "access-policies",
    "egress-policy", "egress-policies", "csi-driver", "csi-drivers",
    "external-volume-class", "external-volume-classes",
}
K8S_ATE_CRD_RESOURCES = {"workerpool", "workerpools", "sandboxconfig", "sandboxconfigs"}
_WORKLOAD_RES = {"all", "ds", "daemonset", "daemonsets", "deploy", "deployment", "deployments", "sts", "statefulset", "statefulsets", "pvc", "persistentvolumeclaim", "persistentvolumeclaims"}

# Table mapping kubectl flags -> parsed bucket name
_KCTL_LIST_FLAG_MAP = {
    "-f": "files", "--filename": "files", "-k": "files", "--kustomize": "files",
    "-l": "labels", "--selector": "labels",
    "--field-selector": "fields", "--raw": "raw",
    "-p": "patches", "--patch": "patches", "--patch-file": "patch_files",
}
_KCTL_ATTACHED_SHORT = {"-n": ("ns", False), "-f": ("files", True), "-k": ("files", True), "-l": ("labels", True)}


def _ask(msg: str, kind: str = "warning") -> Tuple[str, str]:
    return ("force_ask", f"agent-substrate-kit {kind}: {msg}")


def has_unresolved_expr(s: str) -> bool:
    return ("$" in s) or ("`" in s) or s.startswith(("<(", ">("))


def has_substrate_gke_hint(text: str) -> bool:
    if not text:
        return False
    cleaned = re.sub(r"\bate-analytics(?:-[a-z0-9-]+)?\b", "", text, flags=re.IGNORECASE)
    return bool(SUBSTRATE_GKE_HINT_RE.search(cleaned))


def is_substrate_bucket(text: str, allow_unresolved: bool = False) -> bool:
    for tok in text.split():
        clean = tok.strip("'\",;()")
        if clean.lower().startswith("gs://"):
            body = clean[5:]
            if allow_unresolved and ("$" in body or "`" in body):
                return True
            cleaned_body = re.sub(r"\bate-analytics(?:-[a-z0-9-]+)?\b", "", body, flags=re.IGNORECASE)
            if SUBSTRATE_BUCKET_NAME_RE.search(cleaned_body):
                return True
    return False


def body_mentions_substrate_k8s(body: str) -> bool:
    if not body:
        return False
    return bool(
        re.search(r'apiVersion\s*:\s*["\']?ate\.dev/', body, re.IGNORECASE)
        or re.search(r'kind\s*:\s*["\']?(?:WorkerPool|SandboxConfig)\b', body)
        or re.search(r'\b(?:ate-system|ate-demo(?:-[a-z0-9-]+)?|ate-postgres|data-postgres|atelet|ate-api-server|atenet)\b', body, re.IGNORECASE)
    )


def body_scales_workerpool_zero(body: str) -> bool:
    return bool(body and re.search(r'kind\s*:\s*["\']?WorkerPool\b', body) and re.search(r'["\']?replicas["\']?\s*:\s*-?0+\b', body))


def patch_sets_replicas_zero(patch_text: str) -> bool:
    if not patch_text:
        return False
    return bool(
        re.search(r'["\']?replicas["\']?\s*:\s*-?0+\b', patch_text)
        or (re.search(r'/spec/replicas["\']?', patch_text) and re.search(r'["\']?value["\']?\s*:\s*-?0+\b', patch_text))
    )


def is_zero_replicas(val: Optional[str]) -> bool:
    return bool(val is not None and re.match(r"^-?0+$", val.strip()))


def has_dry_run_flag(toks: List[str]) -> bool:
    dry = False
    i, n = 0, len(toks)
    val_flags = (KUBECTL_GLOBAL_VAL_FLAGS | KUBECTL_POST_VERB_VAL_FLAGS) - {"--dry-run"}
    while i < n:
        t = toks[i]
        if t == "--":
            break
        if t.startswith("--dry-run="):
            dry = t.split("=", 1)[1].lower() in ("client", "server", "true")
        elif t == "--dry-run":
            if i + 1 < n and toks[i + 1].lower() in ("client", "server", "none", "true", "false"):
                dry = toks[i + 1].lower() in ("client", "server", "true")
                i += 2
                continue
            dry = True
        elif t.startswith("-") and "=" not in t and t in val_flags and i + 1 < n:
            i += 2
            continue
        i += 1
    return dry


def parse_kubectl_args(toks: List[str]) -> Dict[str, Any]:
    """Table-driven kubectl argument parser (handles attached flags, `-Rf`, `$`-pre-verb, fast read-only exit)."""
    res: Dict[str, Any] = {
        "verb": "", "verb_idx": -1, "pos": [], "unresolved_pre_verb": [],
        "ns": "", "files": [], "labels": [], "fields": [], "raw": [],
        "patches": [], "patch_files": [], "replicas": None,
        "has_all": False, "has_all_ns": False, "has_force": False, "has_prune": False, "has_help": False,
    }
    i, n, after_dd = 1, len(toks), False
    while i < n:
        t = toks[i]
        if t == "--":
            after_dd = True
            i += 1
            continue
        if after_dd:
            res["pos"].append(t)
            i += 1
            continue
        if t in ("-h", "--help"):
            res["has_help"] = True
            i += 1
            continue
        # Combined short flags ending in `f`/`k` (e.g. `-Rf manifests/`)
        if len(t) > 2 and re.match(r"^-[A-Za-z]+[fk]$", t) and i + 1 < n:
            res["files"].append(toks[i + 1])
            i += 2
            continue
        # Attached short flags (`-nate-system`, `-n=ate-system`, `-fdir`, `-kdir`, `-la=b`)
        if len(t) > 2 and t[:2] in _KCTL_ATTACHED_SHORT:
            bucket, is_list = _KCTL_ATTACHED_SHORT[t[:2]]
            val = t[3:] if t[2] == "=" else t[2:]
            if is_list:
                res[bucket].append(val)
            else:
                res[bucket] = val
            i += 1
            continue
        # `--flag=val` or `--flag val` for tracked scalar & list flags
        flag_name, eq_val = (t.split("=", 1) if "=" in t else (t, None))
        if flag_name in ("-n", "--namespace"):
            if eq_val is not None:
                res["ns"] = eq_val
                i += 1
            elif i + 1 < n:
                res["ns"] = toks[i + 1]
                i += 2
            else:
                i += 1
            continue
        if flag_name == "--replicas":
            if eq_val is not None:
                res["replicas"] = eq_val
                i += 1
            elif i + 1 < n:
                res["replicas"] = toks[i + 1]
                i += 2
            else:
                i += 1
            continue
        if flag_name in _KCTL_LIST_FLAG_MAP:
            bucket = _KCTL_LIST_FLAG_MAP[flag_name]
            if eq_val is not None:
                res[bucket].append(eq_val)
                i += 1
            elif i + 1 < n:
                res[bucket].append(toks[i + 1])
                i += 2
            else:
                i += 1
            continue
        if t == "--all":
            res["has_all"] = True
        elif t in ("-A", "--all-namespaces"):
            res["has_all_ns"] = True
        elif t in ("--force", "--force=true"):
            res["has_force"] = True
        elif t in ("--prune", "--prune=true"):
            res["has_prune"] = True
        elif t.startswith("-"):
            if "=" not in t and t not in KUBECTL_BOOL_FLAGS and i + 1 < n:
                if not res["verb"]:
                    nxt = toks[i + 1]
                    if not nxt.startswith("--") and (t in KUBECTL_GLOBAL_VAL_FLAGS or nxt.lower() not in KUBECTL_VERBS):
                        i += 2
                        continue
                elif t in KUBECTL_POST_VERB_VAL_FLAGS:
                    i += 2
                    continue
        elif not res["verb"]:
            if "$" in t or "`" in t:
                res["unresolved_pre_verb"].append(t)
            else:
                res["verb"] = t.lower()
                res["verb_idx"] = i
                if res["verb"] == "ate" or (res["verb"] in KUBECTL_READONLY_VERBS and n > 200):
                    break
        else:
            res["pos"].append(t)
        i += 1
    return res


def evaluate_ate_subcommand(ate_tokens: List[str]) -> Decision:
    ate_pos: List[str] = []
    i, n, after_dd = 0, len(ate_tokens), False
    while i < n:
        t = ate_tokens[i]
        if t == "--":
            after_dd = True
        elif after_dd:
            ate_pos.append(t.lower())
        elif t in ("-h", "--help"):
            return None
        elif t.startswith("-"):
            if "=" not in t and t in ATE_VAL_FLAGS and i + 1 < n:
                i += 2
                continue
        else:
            ate_pos.append(t.lower())
        i += 1
    if not ate_pos:
        return None
    verb = ate_pos[0]
    if verb == "delete":
        if len(ate_pos) >= 2 and ate_pos[1] in ATE_DELETE_RESOURCES:
            if ate_pos[1] in ("tag", "tags"):
                return _ask("Deleting an Agent Substrate Tag deletes its snapshot; any Actor created from that Tag that has not yet been suspended becomes unrecoverable. Confirm before deleting.")
            return _ask("Destructive Agent Substrate delete command detected. Confirm target atespace and resource before proceeding.")
        return _ask("Destructive 'kubectl ate delete' command detected. Confirm target atespace and resource before proceeding.")
    if verb == "revert":
        return _ask("'kubectl ate revert' discards live execution and any unsynced node-local state of a RUNNING actor (safe only when rolling back a CRASHED or stuck actor). Confirm before proceeding.")
    if verb == "admin" and len(ate_pos) >= 2 and ate_pos[1] == "remove-jwt-key":
        return _ask("'kubectl ate admin remove-jwt-key' removes an active Actor JWT signing key; verify relying parties have rotated before proceeding.")
    return None


def _eval_kind(expanded_toks: List[str]) -> Decision:
    if any(t in ("-h", "--help") for t in expanded_toks[1:]):
        return None
    pos_k = [t for t in expanded_toks[1:] if not t.startswith("-")]
    if len(pos_k) >= 2 and pos_k[0] == "delete" and pos_k[1] in ("cluster", "clusters"):
        kname = ""
        for ki, kt in enumerate(expanded_toks[1:], start=1):
            if kt == "--name" and ki + 1 < len(expanded_toks):
                kname = expanded_toks[ki + 1]
            elif kt.startswith("--name="):
                kname = kt.split("=", 1)[1]
        if not kname or has_unresolved_expr(kname) or has_substrate_gke_hint(kname) or kname.lower() in ("ate", "kind", "substrate"):
            return _ask("'kind delete cluster' destroys the local Kubernetes cluster hosting Agent Substrate. Confirm before proceeding.")
    return None


def _eval_ate_setup(expanded_toks: List[str], env_vars: Dict[str, str], cwd: str, vfiles: Dict[str, str], written_paths, deadline) -> Decision:
    args = expanded_toks[1:]
    if any(t in ("-h", "--help") for t in args):
        return None
    if any(t == "delete" for t in args):
        if "ate-system" in args:
            return _ask("'ate-setup delete ate-system' tears down Agent Substrate components, CRDs, RBAC, the 500 GiB PostgreSQL disk, and the installer kubeconfig. Confirm target cluster before proceeding.")
        return _ask("'ate-setup delete' tears down Agent Substrate deployment/demo resources. Confirm target cluster and scope before proceeding.")
    if any(t in ("--no-atenet-egress", "--no-atenet-egress=true") for t in args):
        return _ask("'--no-atenet-egress' disables atenet default-deny egress enforcement and secret injection. Confirm explicit intent.")

    has_preview_flag = False
    for pi, pt in enumerate(args):
        if pt == "--preview":
            if pi + 1 < len(args) and not args[pi + 1].startswith("-"):
                has_preview_flag |= args[pi + 1].strip().lower() not in ("", "false", "none")
            else:
                has_preview_flag = True
        elif pt.startswith("--preview="):
            has_preview_flag |= pt.split("=", 1)[1].strip().strip("'\"").lower() not in ("", "false", "none")
    has_preview_env = bool(env_vars.get("ATE_PREVIEW", "").strip().strip("'\""))
    cfg_preview, cfg_reason = config_file_enables_preview(args, env_vars, cwd, vfiles, written_paths, deadline=deadline)
    if has_preview_flag or has_preview_env or cfg_preview:
        detail = cfg_reason if cfg_preview else "Enabling server-side preview gates on ate-setup (--preview or ATE_PREVIEW)"
        return _ask(f"{detail} forfeits Agent Substrate control-plane upgrade rollback guarantees. Confirm explicit intent.", kind="notice")
    return None


def _eval_gcloud(expanded_toks: List[str], cmd_obj, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, depth, callbacks) -> Decision:
    positionals: List[str] = []
    after_dd_toks: List[str] = []
    flags_map: Dict[str, str] = {}
    i, n = 1, len(expanded_toks)
    while i < n:
        t = expanded_toks[i]
        if t == "--":
            after_dd_toks = expanded_toks[i + 1:]
            positionals.extend(after_dd_toks)
            break
        if t in ("-h", "--help"):
            return None
        if t.startswith("-"):
            if "=" in t:
                k, v = t.split("=", 1)
                flags_map[k] = v
            elif t in GCLOUD_BOOL_FLAGS or t.startswith(("--enable-", "--no-")):
                flags_map[t] = "true"
            elif i + 1 < n and not expanded_toks[i + 1].startswith("--") and (positionals or expanded_toks[i + 1].lower() not in GCLOUD_TOP_VERBS):
                flags_map[t] = expanded_toks[i + 1]
                i += 2
                continue
            else:
                flags_map[t] = "true"
        else:
            positionals.append(t)
        i += 1

    if positionals and positionals[0] in ("alpha", "beta"):
        positionals = positionals[1:]
    if len(positionals) < 2:
        return None

    grp, sub = positionals[0], positionals[1]
    if grp == "compute" and sub == "ssh":
        if flags_map.get("--command"):
            return callbacks["analyze"](flags_map["--command"], state=state, budget=budget, depth=depth + 1)
        if after_dd_toks:
            return callbacks["dispatch"](after_dd_toks, cmd_obj, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, depth)
        return None

    if (grp == "storage" and sub == "rm") or (len(positionals) >= 3 and grp == "storage" and sub == "buckets" and positionals[2] == "delete"):
        if is_substrate_bucket(" ".join(positionals[2:]), allow_unresolved=True):
            return _ask("Deleting an Agent Substrate (or unresolved variable) Cloud Storage snapshot bucket/objects can permanently break Golden Snapshots and suspended Actors. Confirm before proceeding.")
        return None

    if len(positionals) >= 3 and grp == "compute" and sub == "instances" and positionals[2] == "delete":
        if has_substrate_gke_hint(" ".join(positionals[3:])) or any(has_unresolved_expr(p) for p in positionals[3:]):
            return _ask("Deleting a GKE node VM hosting Agent Substrate Workers (or unresolved VM target) abruptly crashes running Actors on that node. Confirm before proceeding.")
        return None

    if len(positionals) >= 3 and grp == "container" and sub in ("clusters", "node-pools"):
        action = positionals[2]
        target_toks = positionals[3:] + [flags_map.get("--cluster", ""), flags_map.get("--node-pool", ""), flags_map.get("--node-labels", "")]
        hint_scope = " ".join(target_toks)
        is_sub = has_substrate_gke_hint(hint_scope)
        has_unres = any(has_unresolved_expr(t) for t in target_toks if t)

        if sub == "clusters" and action == "delete" and (is_sub or has_unres):
            return _ask("Deleting a GKE cluster (or unresolved cluster variable) without tearing down ate-system first ('ate-setup delete ate-system' + waiting for PV deletion) can leave behind a billable 500 GiB PostgreSQL Persistent Disk (data-postgres-0). Confirm ate-system is already deleted.")
        if sub == "node-pools" and action == "delete" and (is_sub or has_unres):
            return _ask("Deleting an Agent Substrate node pool (or unresolved node-pool variable) terminates Worker nodes and can crash active Actors. Confirm all Actors are suspended first.")
        if sub == "clusters" and action == "resize" and (is_sub or has_unres) and is_zero_replicas(flags_map.get("--num-nodes")):
            return _ask("Resizing an Agent Substrate node pool to 0 nodes terminates running Workers and can crash active Actors. Confirm all Actors are suspended first.")

        if action in ("create", "create-auto", "update") and is_sub:
            is_sys = sub == "node-pools" and (
                bool(SYSTEM_POOL_RE.search(hint_scope))
                or any(k in flags_map.get("--node-labels", "") for k in ("ate-postgres", "ate-system-infra"))
            )
            bad: List[str] = []
            if action == "create-auto":
                bad.append("GKE Autopilot (create-auto) is unsupported for Agent Substrate")
            if not is_sys:
                if re.match(r"^e2-", flags_map.get("--machine-type", ""), re.IGNORECASE):
                    bad.append("e2-* mixed-CPU VMs are unsupported for Agent Substrate Worker nodes (breaks cross-worker MEMORY snapshots; system-infra/postgres pools are exempt)")
                if "--sandbox" in flags_map:
                    bad.append("GKE Sandbox (--sandbox) conflicts with Agent Substrate's bundled gVisor/microVM runtime on Worker pools")
            if "--spot" in flags_map or "--preemptible" in flags_map:
                bad.append("Avoid Spot/Preemptible VMs for stateful Agent Substrate actors (15s-2m preemption notice < 30m suspend window)")
            if flags_map.get("--release-channel", "").lower() == "extended":
                bad.append("Extended release channel is unsupported by the Agent Substrate installer")
            if bad:
                return _ask("; ".join(bad) + ". Confirm only if intentional.")
    return None


def _expand_manifest_specs(raw_files: List[str]) -> List[str]:
    out: List[str] = []
    for rf in raw_files:
        if rf.startswith(("<(", "http://", "https://")) or normalize_stdin_file(rf):
            out.append(rf)
        elif "," in rf:
            out.extend(p.strip() for p in rf.split(",") if p.strip())
        else:
            out.append(rf)
    return out


def _eval_kubectl(expanded_toks: List[str], cmd_obj, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, is_xargs, depth, callbacks) -> Decision:
    if has_dry_run_flag(expanded_toks[1:]):
        return None
    parsed = parse_kubectl_args(expanded_toks)
    if parsed["has_help"]:
        return None

    verb = parsed["verb"]
    joined = " ".join(expanded_toks)
    env_vars, cwd, vfiles, written_paths = state["env"], state["cwd"], state["vfiles"], state.get("written_paths", set())

    if parsed["unresolved_pre_verb"] and (not verb or verb not in KUBECTL_VERBS):
        if INDIRECT_SUBSTRATE_HINT_RE.search(joined) or parsed["files"] or parsed["ns"] or verb in ("ns", "namespace", "namespaces", "workerpool", "workerpools", "pvc", "pv", "sts", "statefulset", "deploy", "deployment", "crd", "pod", "pods", "node", "nodes"):
            return _ask(f"Unresolved kubectl subcommand `{parsed['unresolved_pre_verb'][0]}`; review manually before executing.")

    if verb == "ate":
        return evaluate_ate_subcommand(expanded_toks[parsed["verb_idx"] + 1:])
    if verb in KUBECTL_READONLY_VERBS:
        return None
    if verb == "config" and parsed["pos"] and parsed["pos"][0].lower() == "set-context" and parsed["ns"]:
        state["k8s_ns"] = parsed["ns"]
        return None
    if verb == "exec" and "--" in expanded_toks:
        dd = expanded_toks.index("--")
        return callbacks["dispatch"](expanded_toks[dd + 1:], cmd_obj, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, depth) if dd + 1 < len(expanded_toks) else None

    explicit_ns = parsed["ns"]
    ns_val = explicit_ns or state.get("k8s_ns", "")
    pos = parsed["pos"]
    manifest_specs = _expand_manifest_specs(parsed["files"])
    label_vals, field_vals, raw_vals = parsed["labels"], parsed["fields"], parsed["raw"]
    has_all, has_all_ns = parsed["has_all"], parsed["has_all_ns"]

    is_destructive = (
        verb in ("delete", "drain", "patch")
        or (verb == "replace" and parsed["has_force"])
        or (verb == "scale" and is_zero_replicas(parsed["replicas"]))
        or (verb == "rollout" and pos and pos[0].lower() == "restart")
    )
    if is_destructive:
        if has_unresolved_expr(ns_val):
            return _ask(f"Destructive 'kubectl {verb}' uses an unresolved namespace `{ns_val}`; confirm no Agent Substrate / ate-system resources are targeted.")
        if any(has_unresolved_expr(x) for x in label_vals + field_vals + raw_vals):
            return _ask(f"Destructive 'kubectl {verb}' uses an unresolved selector or raw API expression; confirm no Agent Substrate resources are targeted.")

    if verb == "apply" and parsed["has_prune"] and (ns_val == "ate-system" or has_all_ns or has_unresolved_expr(ns_val) or (ns_val and ATE_NS_RE.match(ns_val))):
        return _ask(f"'kubectl apply --prune' in `{ns_val or 'all namespaces'}` can delete Agent Substrate control-plane or WorkerPool resources. Confirm before proceeding.")

    if verb in ("apply", "replace") and manifest_specs and not parsed["has_force"]:
        for mf in manifest_specs:
            if normalize_stdin_file(mf):
                if any(body_scales_workerpool_zero(b) for _, b, _ in cmd_obj.heredocs):
                    return _ask("Applying a WorkerPool manifest with `replicas: 0` terminates sandbox workers and can crash active Actors. Confirm all Actors are suspended first.")
                continue
            if has_unresolved_expr(mf) or any(ch in mf for ch in ("*", "?", "[")):
                continue
            c_txt, c_ex, _ = read_ref_content(mf, cwd, env_vars, vfiles, allow_dir=True, deadline=budget.deadline)
            if c_ex and c_txt and body_scales_workerpool_zero(c_txt):
                return _ask(f"Applying/replacing `{mf}` sets WorkerPool `replicas: 0`, terminating active sandbox workers. Confirm all Actors are suspended first.")

    if verb == "scale" and is_zero_replicas(parsed["replicas"]):
        if is_xargs or any(has_unresolved_expr(p) for p in pos):
            return _ask("Dynamic 'kubectl scale --replicas=0' with unresolved target; confirm no Agent Substrate WorkerPool or control-plane workload is targeted.")
        res_exp = [e for p in pos for e in expand_braces_simple(p)]
        first = res_exp[0].lower() if res_exp else ""
        base = first.split("/", 1)[0].split(".", 1)[0]
        if base in K8S_ATE_CRD_RESOURCES or ATE_CRD_GROUP_RE.search(first.split("/", 1)[0]):
            return _ask("Scaling a WorkerPool to 0 replicas terminates sandbox workers and can crash active Actors. Confirm all Actors are suspended first.")
        if ns_val == "ate-system" or (ns_val and ATE_NS_RE.match(ns_val)):
            return _ask(f"Scaling a workload in namespace `{ns_val}` to 0 disrupts Agent Substrate. Confirm before proceeding.")
        for f in manifest_specs:
            if has_unresolved_expr(f) or f.startswith(("http://", "https://", "/dev/fd/", "/proc/self/fd/")) or any(ch in f for ch in ("*", "?", "[")) or SUBSTRATE_FILE_RE.search(f):
                return _ask(f"Scaling Agent Substrate or dynamic manifest `{f}` to 0 replicas. Confirm before proceeding.")
            content, exists, too_large = read_ref_content(f, cwd, env_vars, vfiles, allow_dir=True, deadline=budget.deadline)
            if not exists or too_large or content is None or body_mentions_substrate_k8s(content):
                return _ask(f"Scaling Agent Substrate or unverified manifest `{f}` to 0 replicas. Confirm before proceeding.")
        return None

    if verb == "patch":
        patch_chunks = list(parsed["patches"])
        patch_unreadable = any(has_unresolved_expr(p) for p in parsed["patches"])
        for pf in parsed["patch_files"]:
            if has_unresolved_expr(pf) or pf.startswith(("/dev/fd/", "/proc/self/fd/")):
                patch_unreadable = True
                continue
            pc, pex, ptl = read_ref_content(pf, cwd, env_vars, vfiles, deadline=budget.deadline)
            if not pex or ptl or pc is None:
                patch_unreadable = True
            else:
                patch_chunks.append(pc)
        first = pos[0].lower() if pos else ""
        base = first.split("/", 1)[0].split(".", 1)[0]
        is_target_sub = base in K8S_ATE_CRD_RESOURCES or ATE_CRD_GROUP_RE.search(first.split("/", 1)[0]) or ns_val == "ate-system" or (ns_val and ATE_NS_RE.match(ns_val))
        if is_target_sub and (patch_unreadable or patch_sets_replicas_zero("\n".join(patch_chunks))):
            return _ask("Patching an Agent Substrate WorkerPool or control-plane workload (to 0 replicas or via dynamic patch) disrupts the control plane or crashes active Actors. Confirm before proceeding.")
        return None

    if verb == "rollout" and pos and pos[0].lower() == "restart":
        if (ns_val and ATE_NS_RE.match(ns_val)) or (ns_val != "polkadot" and WORKER_POD_RE.search(" ".join(pos[1:]))) or "ate.dev/worker-pool" in " ".join(label_vals):
            return _ask("Restarting a WorkerPool Deployment or workload in an Agent Substrate namespace can terminate active Actors. Confirm before proceeding.")
        return None

    if verb == "drain":
        lbl_text = " ".join(label_vals)
        if is_xargs or any(has_unresolved_expr(p) for p in pos) or has_substrate_gke_hint(" ".join(pos) + " " + lbl_text) or "ate.dev" in lbl_text:
            return _ask("Draining an Agent Substrate Worker node (or dynamic node target) can crash running Actors before the 30m suspend window completes. Confirm before proceeding.")
        return None

    if not (verb == "delete" or (verb == "replace" and parsed["has_force"])):
        return None
    return _eval_kubectl_delete(parsed, explicit_ns, ns_val, manifest_specs, cmd_obj, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, is_xargs)


def _eval_kubectl_delete(parsed: Dict[str, Any], explicit_ns: str, ns_val: str, manifest_specs: List[str], cmd_obj, upstream_text: str, upstream_heredocs: List[Tuple[str, bool]], upstream_last_cat: List[str], state: dict, budget, is_xargs: bool) -> Decision:
    env_vars, cwd, vfiles, written_paths = state["env"], state["cwd"], state["vfiles"], state.get("written_paths", set())
    pos, label_vals, field_vals, raw_vals = parsed["pos"], parsed["labels"], parsed["fields"], parsed["raw"]
    has_all, has_all_ns = parsed["has_all"], parsed["has_all_ns"]

    if any(INDIRECT_SUBSTRATE_HINT_RE.search(rv) or "namespaces/ate-system" in rv.lower() for rv in raw_vals):
        return _ask("Destructive raw Kubernetes API call targeting Agent Substrate resources (`--raw`). Confirm before proceeding.")

    if ns_val == "ate-system":
        first_res = pos[0].lower().split("/", 1)[0].split(".", 1)[0] if pos else ""
        is_single_pod = first_res in ("pod", "pods", "po") and not (has_all or manifest_specs or is_xargs) and not any(has_unresolved_expr(p) for p in pos)
        if not is_single_pod:
            return _ask("Deleting control-plane workloads, PVCs, or all resources inside namespace ate-system disrupts Agent Substrate or destroys bundled PostgreSQL state. Confirm before proceeding.")

    if any(normalize_stdin_file(f) for f in manifest_specs):
        all_heredocs = [(b, dq) for _, b, dq in cmd_obj.heredocs] + list(upstream_heredocs)
        if all_heredocs:
            for hbody, dq in all_heredocs:
                eff = hbody if dq else expand_vars_in_str(hbody, env_vars, cwd=cwd)
                if body_mentions_substrate_k8s(eff):
                    return _ask("Deleting Agent Substrate / ate-system manifests via stdin (`kubectl delete -f -`). Confirm before proceeding.")
                if (not dq) and ("$" in eff or "`" in eff):
                    return _ask("Unquoted heredoc passed to 'kubectl delete -f -' contains unresolved variable/command substitution; confirm no Agent Substrate resources are targeted.")
            return None
        if INDIRECT_SUBSTRATE_HINT_RE.search(upstream_text):
            return _ask("Piping Agent Substrate resources into 'kubectl delete -f -'. Confirm before proceeding.")
        if upstream_last_cat:
            all_ok = True
            for f in upstream_last_cat:
                c, ex, tl = read_ref_content(f, cwd, env_vars, vfiles, allow_dir=False, deadline=budget.deadline)
                if not ex or c is None or tl:
                    all_ok = False
                    break
                if body_mentions_substrate_k8s(c):
                    return _ask(f"Deleting Agent Substrate manifests from `{f}` via stdin. Confirm before proceeding.")
            if all_ok:
                return None
        return _ask("Deleting Kubernetes resources from an opaque stdin stream (`kubectl delete -f -`); confirm no Agent Substrate / ate-system resources are included.")

    for f in manifest_specs:
        if has_unresolved_expr(f) or f.startswith(("http://", "https://", "/dev/fd/", "/proc/self/fd/")) or any(ch in f for ch in ("*", "?", "[")) or "{}" in f:
            return _ask(f"Deleting Kubernetes resources from a dynamic, glob, fd, or remote manifest source (`-f {f}`); confirm no Agent Substrate resources are targeted.")
        if SUBSTRATE_FILE_RE.search(f):
            return _ask("Deleting Agent Substrate manifests via '-f/-k' may terminate active workers or control-plane state. Confirm before proceeding.")
        resolved_f = resolve_path(f, cwd, env_vars)
        if resolved_f in written_paths and resolved_f not in vfiles:
            return _ask(f"Deleting Kubernetes manifest `{f}` dynamically generated earlier in this command; confirm no Agent Substrate resources are targeted.")
        content, exists, too_large = read_ref_content(f, cwd, env_vars, vfiles, allow_dir=True, deadline=budget.deadline)
        if not exists:
            return _ask(f"Manifest target `{f}` does not exist at hook time (unverifiable); confirm no Agent Substrate resources are targeted.")
        if content and body_mentions_substrate_k8s(content):
            return _ask(f"Manifest target `{f}` contains Agent Substrate / ate-system resources. Confirm before deleting.")
        if too_large or content is None:
            return _ask(f"Manifest target `{f}` is too large, uses a remote base, or is unreadable to verify statically; confirm no Agent Substrate resources are targeted.")

    if is_xargs:
        return _ask("Bulk/indirect 'kubectl delete' via xargs; confirm no Agent Substrate / ate-system resources are targeted.")
    for p in pos:
        if has_unresolved_expr(p):
            return _ask(f"Indirect/dynamic 'kubectl delete' targeting unresolved expression `{p}`; confirm no Agent Substrate / ate-system resources are targeted.")
    if not pos and not manifest_specs and (upstream_text or cmd_obj.proc_substs):
        return _ask("Indirect 'kubectl delete' from piped/substituted input; confirm no Agent Substrate resources are targeted.")

    # Parse literal positional resource types and names
    expanded_pos = [e for p in pos for e in expand_braces_simple(p)]
    res_types: List[str] = []
    res_names: List[str] = []
    if expanded_pos:
        if "/" in expanded_pos[0]:
            for item in expanded_pos:
                if "/" in item:
                    rt, rn = item.split("/", 1)
                    res_types.append(rt.lower())
                    res_names.append(rn)
                else:
                    res_names.append(item)
        elif all(p.lower().split(".", 1)[0] in K8S_ATE_CRD_RESOURCES or ATE_CRD_GROUP_RE.search(p) for p in expanded_pos):
            res_types = [p.lower() for p in expanded_pos]
        else:
            res_types = [p.lower() for p in expanded_pos[0].split(",") if p]
            res_names = expanded_pos[1:]

    res_bases = [rt.split(".", 1)[0] for rt in res_types]
    lbl_text, fld_text, names_text = " ".join(label_vals), " ".join(field_vals), " ".join(res_names)

    if any(b in K8S_ATE_CRD_RESOURCES for b in res_bases) or any(ATE_CRD_GROUP_RE.search(rt) for rt in res_types):
        return _ask("Deleting a WorkerPool or SandboxConfig terminates sandbox workers and can crash active Actors. Confirm all Actors are suspended before proceeding.")
    if has_all and has_all_ns and any(b in _WORKLOAD_RES for b in res_bases):
        return _ask("Deleting all cluster workloads/PVCs across all namespaces (`--all -A`) destroys Agent Substrate's control plane and active Workers. Confirm before proceeding.")
    if has_all and ns_val and ATE_NS_RE.match(ns_val) and any(b in _WORKLOAD_RES for b in res_bases):
        return _ask(f"Deleting all `{','.join(res_bases)}` in Agent Substrate namespace `{ns_val}`. Confirm before proceeding.")
    if any(b in ("ns", "namespace", "namespaces") for b in res_bases):
        if has_all or "ate-system" in lbl_text or "ate.dev" in lbl_text or "ate-system" in fld_text or any(ATE_NS_RE.match(rn) for rn in res_names) or any(re.search(r"metadata\.name=(?!ate-analytics(?:\b|-))ate-[a-z0-9-]+", fv, re.IGNORECASE) for fv in field_vals):
            return _ask("Deleting an Agent Substrate namespace (`ate-system` or `ate-*`) tears down the control plane or active WorkerPools (on GKE prefer 'ate-setup delete ate-system' first to release the 500 GiB PostgreSQL disk). Confirm before proceeding.")
    if any(b in ("pvc", "persistentvolumeclaim", "persistentvolumeclaims") for b in res_bases):
        if (not explicit_ns or explicit_ns == "ate-system" or has_unresolved_expr(explicit_ns)) and re.search(r"(data-postgres|ate-postgres)", names_text, re.IGNORECASE):
            return _ask("Deleting PostgreSQL PVCs (`data-postgres-*`) destroys Agent Substrate control-plane state. Confirm before proceeding.")
    if any(b in ("pv", "persistentvolume", "persistentvolumes") for b in res_bases):
        if has_all or re.search(r"(ate-system|postgres|ate-postgres)", names_text, re.IGNORECASE):
            return _ask("Deleting Agent Substrate PersistentVolumes (or all PVs) can destroy the bundled PostgreSQL database. Confirm before proceeding.")
    if any(b in ("crd", "crds", "customresourcedefinition", "customresourcedefinitions") for b in res_bases):
        if has_all or any(ATE_CRD_GROUP_RE.search(rn) for rn in res_names):
            return _ask("Deleting an ate.dev CRD cascades deletion of every WorkerPool or SandboxConfig in the cluster. Confirm before proceeding.")
    if any(b in ("no", "node", "nodes") for b in res_bases):
        if has_all or has_substrate_gke_hint(names_text + " " + lbl_text) or "ate.dev" in lbl_text:
            return _ask("Deleting an Agent Substrate Worker node abruptly crashes active Actors running on it. Confirm before proceeding.")
    if any(b in ("deploy", "deployment", "deployments") for b in res_bases):
        if (ns_val != "polkadot" and WORKER_POD_RE.search(names_text)) or "ate.dev/worker-pool" in lbl_text or (ns_val and ATE_NS_RE.match(ns_val)):
            return _ask("Deleting a WorkerPool Deployment terminates active sandbox workers and can crash running Actors. Confirm before proceeding.")
    if any(b in ("pod", "pods", "po") for b in res_bases):
        if "ate.dev/worker-pool" in lbl_text or (ns_val != "polkadot" and WORKER_POD_RE.search(names_text + " " + upstream_text)) or (ns_val and ns_val != "ate-system" and ATE_NS_RE.match(ns_val)) or (has_all and has_all_ns):
            return _ask("Deleting Agent Substrate Worker Pods while they host running Actors puts them into ACTOR_STATE_CRASHED (losing unsaved RAM state). Verify 'kubectl ate get workers' reports 0 active actors or confirm intentional chaos test.")
    return None


def evaluate_target_command(
    toks: List[str],
    cmd_obj,
    upstream_text: str,
    upstream_heredocs: List[Tuple[str, bool]],
    upstream_last_cat: List[str],
    state: dict,
    budget,
    callbacks: Dict[str, Callable],
    is_xargs: bool = False,
    depth: int = 0,
) -> Decision:
    if not toks:
        return None
    env_vars, cwd, vfiles, written_paths = state["env"], state["cwd"], state["vfiles"], state.get("written_paths", set())
    toks = expand_array_tokens(toks, state["arrays"], pos_args=state.get("pos_args"))
    bin_raw = toks[0]
    bin_name = bin_raw.rsplit("/", 1)[-1].split("@", 1)[0].split(":", 1)[0].lower()
    expanded_toks = [expand_vars_in_str(t, env_vars, cwd=cwd) for t in toks]

    if bin_name == "cleanup-gcp":
        return None if any(t in ("-h", "--help") for t in expanded_toks[1:]) else _ask("cleanup-gcp deletes Agent Substrate cluster and GCP storage/IAM resources. Confirm before proceeding.")
    if bin_name in ("delete-kind-cluster.sh", "create-kind-cluster.sh"):
        return _ask(f"`{bin_name}` deletes or recreates the local Agent Substrate Kind cluster. Confirm before proceeding.")
    if bin_name == "teardown.sh":
        resolved_script = resolve_path(bin_raw, cwd, env_vars)
        if TEARDOWN_SCRIPT_PATH_RE.search(resolved_script) or TEARDOWN_SCRIPT_PATH_RE.search(bin_raw):
            return _ask("Agent Substrate teardown script deletes cluster and storage resources. Confirm before proceeding.")
        content, exists, too_large = read_ref_content(bin_raw, cwd, env_vars, vfiles, deadline=budget.deadline)
        return callbacks["inspect_script"](content, exists, too_large, bin_raw, state, budget, depth)
    if bin_name == "kind":
        return _eval_kind(expanded_toks)
    if bin_name == "ate-setup":
        return _eval_ate_setup(expanded_toks, env_vars, cwd, vfiles, written_paths, budget.deadline)
    if bin_name == "gsutil":
        if any(t in ("rm", "rb") for t in expanded_toks[1:]) and is_substrate_bucket(" ".join(expanded_toks), allow_unresolved=True):
            return _ask("Deleting an Agent Substrate (or unresolved variable) snapshot bucket or objects can permanently break Golden Snapshots and suspended Actors. Confirm before proceeding.")
        return None
    if bin_name == "gcloud":
        return _eval_gcloud(expanded_toks, cmd_obj, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, depth, callbacks)
    if bin_name == "kubectl-ate":
        return evaluate_ate_subcommand(expanded_toks[1:])
    if bin_name == "kubectl":
        return _eval_kubectl(expanded_toks, cmd_obj, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, is_xargs, depth, callbacks)
    return None
