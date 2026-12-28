#!/usr/bin/env python3
"""Offline static validator for Agent Substrate (ate.dev/v1) and GKE WorkerPool/ComputeClass manifests.

Parses both JSON and YAML into structured Python objects using Python 3 stdlib only (Python 3.8+)
and validates every document through a single unified `validate_doc` pipeline with exact line numbers,
bounded recursion depth, and guaranteed linear progress on malformed flow collections (F10, F17).
"""

import json
import math
import os
import re
import stat
import sys
from typing import Any, Dict, List, Optional, Set, Tuple


MAX_NEST_DEPTH = 128
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB per-file read cap (L5: never OOM on /dev/zero or huge blobs)

# Common non-Kubernetes JSON/JSONC tooling files and dirs skipped during directory walks (L6, F12, F17)
SKIP_DIR_JSON_NAMES = {
    "tsconfig.json", "jsconfig.json", "package.json", "package-lock.json",
    "composer.json", ".eslintrc.json", ".prettierrc.json", "devcontainer.json",
    "launch.json", "settings.json", "tasks.json", "extensions.json",
    "plugin.json", "hooks.json",
}
SKIP_DIR_JSON_RE = re.compile(r'^(?:tsconfig|jsconfig)(?:\.[^/]+)*\.json$', re.IGNORECASE)
SKIP_WALK_DIRS = {".git", ".vscode", "node_modules", ".venv", "venv", "__pycache__"}
STANDALONE_PLACEHOLDER_RE = re.compile(r'^(?:\$\{[A-Za-z0-9_.:-]+\}|\{\{.*?\}\})$')
HELM_DIRECTIVE_RE = re.compile(r'\{\{-?\s*(?:if|else|end|with|range|define|template|include|toYaml|nindent|indent|\.)\b')
MOUNT_BAD_SEG_RE = re.compile(r'(?:^|/)\.\.?(?:/|$)')
SYS_POOL_NAME_RE = re.compile(r'(?:ate-system-infra|ate-postgres|system-infra|postgres-pool)', re.IGNORECASE)

# High-confidence secret value patterns (always ERROR when non-placeholder)
SECRET_VAL_RE = re.compile(
    r'(?:'
    r'ya29\.[A-Za-z0-9._-]+'
    r'|AIza[0-9A-Za-z_-]{20,}'
    r'|(?<![A-Za-z0-9_-])sk-ant-[A-Za-z0-9_-]{16,}'
    r'|(?<![A-Za-z0-9_-])sk-proj-[A-Za-z0-9_-]{16,}'
    r'|(?<![A-Za-z0-9_-])sk-[A-Za-z0-9]{24,}'
    r'|\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}\b'
    r'|\bgh[pousr]_[A-Za-z0-9]{20,}\b'
    r'|\bgithub_pat_[A-Za-z0-9_]{20,}\b'
    r'|\bglpat-[A-Za-z0-9_-]{16,}\b'
    r'|\bhf_[A-Za-z0-9]{20,}\b'
    r'|\bxox[baprs]-[A-Za-z0-9-]{10,}\b'
    r'|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b'
    r'|https://hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]+'
    r'|https://discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]+'
    r'|-----BEGIN [A-Z ]*PRIVATE KEY-----'
    r')'
)

# URL with embedded credentials (supports both `postgres://user:pass@host` and `redis://:pass@host`)
URL_CRED_RE = re.compile(
    r'\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps|http|https)://[^/\s:@"\']*:([^/\s"\']+)@[^\s/"\']+',
    re.IGNORECASE,
)

# Authorization header value with literal Bearer/Basic token (avoids English prose like "Bearer authentication")
AUTH_HEADER_RE = re.compile(
    r'(?:^|["\'\s:=])(?:Bearer|Basic)\s+([A-Za-z0-9._~+/=-]{12,})(?:$|["\'\s,;])',
    re.IGNORECASE,
)

# Secret-like env variable names (plural `_TOKENS$` exempted; singular `*_TOKEN` & `*_WEBHOOK_URL` checked!)
SECRET_NAME_RE = re.compile(
    r'^[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIALS|ACCESS_KEY|AUTH_KEY|LLM_KEY|AUTHORIZATION|WEBHOOK_URL)[A-Z0-9_]*$',
    re.IGNORECASE,
)
SECRET_NAME_EXCLUDE_RE = re.compile(
    r'(?:^TOKENIZER|_TOKENS$|_TOKEN_LIMIT$|_TOKEN_BUDGET$|_PATH$|_FILE$|_DIR$|_COUNT$|_LIMIT$|_BUDGET$|_WINDOW$|_TIMEOUT$|(?<!_WEBHOOK)_URL$|_URI$|_HOST$|_PORT$|_ENDPOINT$|_ENABLED$|_MODE$|_HEADER$|_PROJECT$|_AUDIENCE$|_ISSUER$|_LENGTH$|_MIN_LENGTH$|_MAX_LENGTH$|_POLICY$|_TYPE$|_NAME$|_SCOPE$|_SCOPES$|_PROVIDER$|_REGION$|_ZONE$|_BUCKET$|_EXPIRY$|_TTL$)',
    re.IGNORECASE,
)

PLACEHOLDER_RE = re.compile(
    r'(?:\bplaceholder\b|\bdummy\b|injected-by-atenet|\bchangeme\b|\bexample\b|\bfake\b|\bredacted\b|your[-_]?key|replace[-_]?me|\$\{?[A-Za-z_]|\{\{.*?\}\}|ate-secret://|^<[^>]+>$)',
    re.IGNORECASE,
)
# Repeated dummy placeholder characters inside a secret-shaped token (e.g. `sk-xxxxxxxxxxxx...`, `ghp_000000000000`) (F17)
DUMMY_REPEAT_RE = re.compile(r'(?:[xX]{6,}|[0*]{8,}|[aA]{8,}|(?i:xxxx))')

CLOUD_SECRET_REF_RE = re.compile(
    r'^(?:projects/[^/\s]+/(?:secrets/[^/\s]+(?:/versions/[^/\s]+)?|locations/[^/\s]+/keyRings/[^/\s]+/cryptoKeys/[^/\s]+)|arn:aws:(?:secretsmanager|ssm|kms):[^\s]+)$',
    re.IGNORECASE,
)
BENIGN_PATH_OR_URL_RE = re.compile(
    r'^(?:https?://|gs://|s3://|ate-secret://|/|~/|\./|\.\./|[A-Za-z0-9._/-]+\.(?:json|ya?ml|pem|crt|key|txt|conf|ini)$)',
    re.IGNORECASE,
)
ARG_SECRET_FLAG_RE = re.compile(
    r'^(?:--?)(?:[a-z0-9_-]*(?:api[-_]?key|password|passwd|secret|token|auth[-_]?key))[=](.+)$',
    re.IGNORECASE,
)
ARG_SECRET_FLAG_NAME_RE = re.compile(
    r'^(?:--?)(?:[a-z0-9_-]*(?:api[-_]?key|password|passwd|secret|token|auth[-_]?key))$',
    re.IGNORECASE,
)

# Upstream internal/resources/validate.go forbids exact /dev, plus /dev/pts, /proc, /sys and subpaths (allows /dev/shm) (F12)
FORBIDDEN_MOUNT_RE = re.compile(r'^(/dev$|/dev/pts(?:/.*)?$|/proc(?:/.*)?$|/sys(?:/.*)?$)')
E2_MACHINE_RE = re.compile(r'^e2-[a-z0-9-]+$', re.IGNORECASE)
TEMPLATE_EXPR_RE = re.compile(r'(?:\$\{?[A-Za-z_]|\{\{.*?\}\})')


class LineDict(dict):
    """dict subclass preserving source line numbers for the mapping and each of its keys (F17)."""

    def __init__(self, *args, line: int = 1, **kwargs):
        super().__init__(*args, **kwargs)
        self._line = line
        self._key_lines: Dict[str, int] = {}

    def set_with_line(self, key: str, value: Any, line: int):
        self[key] = value
        self._key_lines[key] = line

    def key_line(self, key: str, fallback: Optional[int] = None) -> int:
        if key in self._key_lines:
            return self._key_lines[key]
        if fallback is not None:
            return fallback
        return self._line


class UnknownAlias:
    def __init__(self, name: str):
        self.name = name


def obj_line(obj: Any, fallback: int = 1) -> int:
    if isinstance(obj, LineDict):
        return obj._line
    return fallback


def key_line(obj: Any, key: str, fallback: int = 1) -> int:
    if isinstance(obj, LineDict):
        return obj.key_line(key, fallback=obj._line)
    return fallback


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    freq: Dict[str, int] = {}
    for ch in s:
        freq[ch] = freq.get(ch, 0) + 1
    n = float(len(s))
    return -sum((c / n) * math.log2(c / n) for c in freq.values())


def is_dummy_secret_token(tok: str) -> bool:
    if PLACEHOLDER_RE.search(tok):
        return True
    if DUMMY_REPEAT_RE.search(tok):
        return True
    return False


def looks_like_auth_token(tok: str) -> bool:
    if is_dummy_secret_token(tok):
        return False
    has_digit = any(c.isdigit() for c in tok)
    has_sym = any(c in "._-/+=" for c in tok)
    has_upper = any(c.isupper() for c in tok)
    has_lower = any(c.islower() for c in tok)
    if has_digit or has_sym:
        return True
    if has_upper and has_lower and len(tok) >= 16 and shannon_entropy(tok) >= 3.3:
        return True
    return False


def detect_high_conf_secret(text: str) -> bool:
    if not text or CLOUD_SECRET_REF_RE.match(text.strip()):
        return False
    for m_sec in SECRET_VAL_RE.finditer(text):
        if not is_dummy_secret_token(m_sec.group(0)):
            return True
    m_url = URL_CRED_RE.search(text)
    if m_url and not is_dummy_secret_token(m_url.group(1)):
        return True
    for m_auth in AUTH_HEADER_RE.finditer(text):
        if looks_like_auth_token(m_auth.group(1)):
            return True
    return False


def check_env_secret(errors: List[str], warnings: List[str], path: str, loc: int, env_name: str, env_val: Any):
    if env_val is None or isinstance(env_val, (dict, list, UnknownAlias)):
        return
    val = str(env_val).strip()
    if not val:
        return
    if detect_high_conf_secret(val):
        errors.append(
            f"{path}:{loc}: Literal credential detected in ActorTemplate env `{env_name}` (snapshots persist env vars); inject secrets out of band via EgressPolicy (`ate-secret://`)."
        )
        return
    if not env_name or is_dummy_secret_token(val) or CLOUD_SECRET_REF_RE.match(val):
        return
    if not SECRET_NAME_RE.match(env_name) or SECRET_NAME_EXCLUDE_RE.search(env_name):
        return

    if env_name.upper().endswith("WEBHOOK_URL"):
        if re.match(r'^https?://[^\s/]+/.{12,}', val, re.IGNORECASE) and not is_dummy_secret_token(val):
            warnings.append(
                f"{path}:{loc}: Suspicious literal webhook URL in `{env_name}`; confirm it does not embed a secret token (use `ate-secret://` egress injection)."
            )
        return

    if BENIGN_PATH_OR_URL_RE.match(val):
        return
    if val.lower() in (
        "true", "false", "yes", "no", "none", "null", "default", "disabled",
        "enabled", "optional", "required", "auto", "inherit", "env", "file", "stdout",
    ):
        return
    if re.match(r'^\d+(?:\.\d+)?$', val):
        return

    if len(val) >= 6:
        warnings.append(
            f"{path}:{loc}: Suspicious literal secret value for `{env_name}` in ActorTemplate; confirm it is not a real credential (use `ate-secret://` egress injection instead)."
        )


def check_arg_secrets(errors: List[str], warnings: List[str], path: str, loc: int, args_list: Any):
    if not isinstance(args_list, list):
        return
    i = 0
    n = len(args_list)
    while i < n:
        item = args_list[i]
        if not isinstance(item, str):
            i += 1
            continue
        s = item.strip()
        if detect_high_conf_secret(s):
            errors.append(
                f"{path}:{loc}: Literal credential detected in ActorTemplate container command/args (snapshots persist args); inject secrets out of band via EgressPolicy (`ate-secret://`)."
            )
            i += 1
            continue
        m_eq = ARG_SECRET_FLAG_RE.match(s)
        if m_eq:
            val = m_eq.group(1).strip().strip("'\"")
            if val and not is_dummy_secret_token(val) and not CLOUD_SECRET_REF_RE.match(val) and not BENIGN_PATH_OR_URL_RE.match(val) and len(val) >= 6:
                warnings.append(
                    f"{path}:{loc}: Suspicious literal secret passed in container command/args (`{s.split('=', 1)[0]}`); use `ate-secret://` egress injection instead."
                )
        elif ARG_SECRET_FLAG_NAME_RE.match(s) and i + 1 < n and isinstance(args_list[i + 1], str):
            val = args_list[i + 1].strip()
            if val and not val.startswith("-") and not is_dummy_secret_token(val) and not CLOUD_SECRET_REF_RE.match(val) and not BENIGN_PATH_OR_URL_RE.match(val) and len(val) >= 6:
                if detect_high_conf_secret(val):
                    errors.append(
                        f"{path}:{loc}: Literal credential detected in ActorTemplate container args (`{s}`); use `ate-secret://` egress injection instead."
                    )
                else:
                    warnings.append(
                        f"{path}:{loc}: Suspicious literal secret passed in container args (`{s}`); use `ate-secret://` egress injection instead."
                    )
                i += 2
                continue
        i += 1


def check_image(errors: List[str], path: str, loc: int, img: Any):
    if isinstance(img, UnknownAlias) or not isinstance(img, str):
        return
    img = img.strip()
    if not img:
        return
    if img.endswith(":latest"):
        errors.append(f"{path}:{loc}: Mutable `:latest` image `{img}` in ActorTemplate; pin an immutable `@sha256:` digest.")
    elif "@sha256:" not in img and not TEMPLATE_EXPR_RE.search(img) and not img.startswith("ko://"):
        errors.append(f"{path}:{loc}: Container image `{img}` is not pinned by `@sha256:` digest; Golden Snapshots require immutable digests.")


def check_mount(errors: List[str], path: str, loc: int, mnt: Any) -> Optional[str]:
    """Mirror upstream internal/resources/validate.go ValidateMountPath (L6, F12).
    Returns normalized clean mount path when valid, or None when invalid."""
    if not isinstance(mnt, str):
        return None
    mnt = mnt.strip()
    if not mnt:
        return None
    bad = (
        (not mnt.startswith("/"))
        or len(mnt) == 1
        or mnt.endswith("/")
        or "//" in mnt
        or ":" in mnt
        or bool(MOUNT_BAD_SEG_RE.search(mnt))
        or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in mnt)
    )
    if bad:
        errors.append(
            f"{path}:{loc}: Invalid volume mountPath `{mnt}`; must be a clean absolute Unix path (starts with '/', not '/', no trailing '/', '//', ':', '.' or '..' segments, or control chars)."
        )
        return None
    if FORBIDDEN_MOUNT_RE.match(mnt):
        errors.append(f"{path}:{loc}: Forbidden volume mountPath `{mnt}`; Agent Substrate blocks `/dev` and paths under `/dev/pts`, `/proc`, and `/sys`.")
        return None
    return mnt


def _dict_contains_key(obj: Any, target_key: str, seen: Set[int], budget: List[int]) -> bool:
    """Cycle- and alias-bomb-safe recursive key search (replaces unguarded json.dumps, L5)."""
    if budget[0] <= 0:
        return False
    budget[0] -= 1
    oid = id(obj)
    if oid in seen:
        return False
    if isinstance(obj, dict):
        seen.add(oid)
        if target_key in obj:
            return True
        for v in obj.values():
            if isinstance(v, (dict, list)) and _dict_contains_key(v, target_key, seen, budget):
                return True
    elif isinstance(obj, list):
        seen.add(oid)
        for item in obj:
            if isinstance(item, (dict, list)) and _dict_contains_key(item, target_key, seen, budget):
                return True
    return False


def walk_worker_infra(
    obj: Any,
    kind: str,
    errors: List[str],
    warnings: List[str],
    path: str,
    loc: int,
    parent_key: str = "",
    depth: int = 0,
    exempt_e2: bool = False,
    seen: Optional[Set[int]] = None,
    budget: Optional[List[int]] = None,
):
    if seen is None:
        seen = set()
    if budget is None:
        budget = [10000]
    if depth > MAX_NEST_DEPTH or budget[0] <= 0:
        return
    budget[0] -= 1
    oid = id(obj)
    if isinstance(obj, (dict, list)):
        if oid in seen:
            return
        seen.add(oid)
    if isinstance(obj, list):
        for item in obj:
            walk_worker_infra(item, kind, errors, warnings, path, obj_line(item, loc), parent_key=parent_key, depth=depth + 1, exempt_e2=exempt_e2, seen=seen, budget=budget)
        return
    if not isinstance(obj, dict):
        return

    cur_loc = obj_line(obj, loc)
    if str(obj.get("operator", "")) in ("NotIn", "DoesNotExist"):
        return

    if "key" in obj and ("operator" in obj or "values" in obj):
        k = str(obj.get("key", ""))
        kl = key_line(obj, "key", cur_loc)
        vals = obj.get("values") or []
        if k == "sandbox.gke.io/runtime":
            errors.append(f"{path}:{kl}: Do not enable GKE Sandbox (`sandbox.gke.io/runtime`) on Agent Substrate Worker nodes.")
        elif k == "cloud.google.com/machine-family" and not exempt_e2:
            if any(str(v).lower() == "e2" for v in (vals if isinstance(vals, list) else [])):
                errors.append(f"{path}:{kl}: Mixed-CPU `e2` machine family is unsupported for Agent Substrate Worker nodes (breaks cross-worker MEMORY snapshot restore; system-infra/postgres pools are exempt).")
        elif k == "node.kubernetes.io/instance-type" and not exempt_e2:
            if any(E2_MACHINE_RE.match(str(v)) for v in (vals if isinstance(vals, list) else [])):
                errors.append(f"{path}:{kl}: Mixed-CPU `e2-*` machine type is unsupported for Agent Substrate Worker nodes (breaks cross-worker MEMORY snapshot restore; system-infra/postgres pools are exempt).")

    for k, v in obj.items():
        if parent_key == "" and k == "metadata":
            continue
        kl = key_line(obj, k, cur_loc)

        if k == "machineFamily" and isinstance(v, str) and v.strip().lower() == "e2" and not exempt_e2:
            errors.append(f"{path}:{kl}: Mixed-CPU `machineFamily: e2` is unsupported for Agent Substrate Worker nodes (breaks cross-worker MEMORY snapshot restore; system-infra/postgres pools are exempt).")
        elif k == "machineType" and isinstance(v, str) and E2_MACHINE_RE.match(v.strip()) and not exempt_e2:
            errors.append(f"{path}:{kl}: Mixed-CPU `e2-*` machine type (`{v}`) is unsupported for Agent Substrate Worker nodes (breaks cross-worker MEMORY snapshot restore; system-infra/postgres pools are exempt).")
        elif k == "podFamily":
            errors.append(f"{path}:{kl}: `podFamily` ComputeClasses require Autopilot mode and are unsupported for Agent Substrate; use node-based ComputeClasses.")
        elif k == "spot" and (v is True or (isinstance(v, str) and v.strip().lower() == "true")):
            warnings.append(f"{path}:{kl}: Avoid Spot VMs for stateful Agent Substrate actors (15s-2m preemption < 30m suspend window).")
        elif k == "sandbox" and kind == "ComputeClass" and isinstance(v, dict):
            st = str(v.get("type", "")).strip().lower()
            if st in ("microvm", "gvisor"):
                errors.append(f"{path}:{key_line(v, 'type', kl)}: Do not enable GKE Sandbox (`sandbox.type: {st}`) on Agent Substrate Worker nodes; Substrate manages its own gVisor/microVM runtime.")
        elif k == "nodeSelector" and isinstance(v, dict):
            if not exempt_e2 and str(v.get("cloud.google.com/machine-family", "")).strip().lower() == "e2":
                errors.append(f"{path}:{key_line(v, 'cloud.google.com/machine-family', kl)}: Mixed-CPU `cloud.google.com/machine-family: e2` nodeSelector is unsupported for Agent Substrate Worker nodes (breaks cross-worker MEMORY snapshot restore).")
            it = str(v.get("node.kubernetes.io/instance-type", "")).strip()
            if not exempt_e2 and E2_MACHINE_RE.match(it):
                errors.append(f"{path}:{key_line(v, 'node.kubernetes.io/instance-type', kl)}: Mixed-CPU `e2-*` nodeSelector (`{it}`) is unsupported for Agent Substrate Worker nodes.")
            if str(v.get("cloud.google.com/gke-spot", "")).strip().lower() == "true":
                warnings.append(f"{path}:{key_line(v, 'cloud.google.com/gke-spot', kl)}: Avoid scheduling stateful Agent Substrate actors onto Spot nodes (`gke-spot: true`).")
            if "sandbox.gke.io/runtime" in v:
                errors.append(f"{path}:{key_line(v, 'sandbox.gke.io/runtime', kl)}: Do not enable GKE Sandbox (`sandbox.gke.io/runtime`) on Agent Substrate Worker nodes.")
        elif k == "nvidia.com/gpu":
            warnings.append(f"{path}:{kl}: Specifying `nvidia.com/gpu` on a WorkerPool/ComputeClass only schedules Worker Pods onto GPU nodes; GPU passthrough into Actor containers is unsupported.")
        elif isinstance(v, (dict, list)):
            walk_worker_infra(v, kind, errors, warnings, path, kl, parent_key=k, depth=depth + 1, exempt_e2=exempt_e2, seen=seen, budget=budget)


def validate_doc(
    errors: List[str],
    warnings: List[str],
    path: str,
    doc: Any,
    loc: int = 1,
    depth: int = 0,
    seen: Optional[Set[int]] = None,
):
    if seen is None:
        seen = set()
    if depth > MAX_NEST_DEPTH or not isinstance(doc, dict):
        return
    if id(doc) in seen:
        return
    seen.add(id(doc))

    cur_loc = obj_line(doc, loc)
    kind = doc.get("kind")
    if isinstance(kind, str) and kind == "List" and isinstance(doc.get("items"), list):
        for item in doc["items"][:500]:
            validate_doc(errors, warnings, path, item, loc=obj_line(item, cur_loc), depth=depth + 1, seen=seen)
        return

    if not isinstance(kind, str) or not kind:
        meta = doc.get("metadata") or {}
        if isinstance(meta, dict) and "atespace" in meta and "containers" in doc:
            kind = "ActorTemplate"
        elif "rules" in doc:
            kind = "EgressPolicy"
        else:
            kind = "Unknown"

    if kind in ("SandboxTemplate", "SandboxClaim", "SandboxWarmPool"):
        warnings.append(
            f"{path}:{key_line(doc, 'kind', cur_loc)}: kind `{kind}` belongs to GKE Agent Sandbox (kubernetes-sigs/agent-sandbox), not Agent Substrate (`ate.dev/v1`)."
        )
    if doc.get("apiVersion") == "ate.dev/v1alpha1":
        errors.append(f"{path}:{key_line(doc, 'apiVersion', cur_loc)}: Obsolete `apiVersion: ate.dev/v1alpha1`; Agent Substrate v1.1.x uses `ate.dev/v1`.")

    if kind == "ActorTemplate":
        vols = doc.get("volumes") or []
        has_durable = isinstance(vols, list) and any(
            isinstance(v, dict) and ("durableDir" in v or "external" in v or "externalVolumeTemplate" in v)
            for v in vols[:500]
        )
        if not has_durable:
            warnings.append(
                f"{path}:{cur_loc}: ActorTemplate has no `durableDir` (or external volume); workspace files will not survive v1->v2 template upgrades."
            )
        if "snapshotsConfig" in doc:
            errors.append(f"{path}:{key_line(doc, 'snapshotsConfig', cur_loc)}: Obsolete ActorTemplate field `snapshotsConfig`; use `snapshotConfig` in Agent Substrate v1.1.x.")
        if "sandboxConfig" in doc:
            errors.append(f"{path}:{key_line(doc, 'sandboxConfig', cur_loc)}: Obsolete `sandboxConfig` inside ActorTemplate; select pools with `workerSelector` in v1.1.x.")
        sc = doc.get("snapshotConfig") or {}
        if isinstance(sc, dict) and "storageLocation" in sc:
            warnings.append(
                f"{path}:{key_line(sc, 'storageLocation', cur_loc)}: `snapshotConfig.storageLocation` requires the `--preview=PerTemplateSnapshotLocation` gate; omit it to inherit cluster `--snapshot-location`."
            )
        if isinstance(vols, list):
            for v in vols[:500]:
                if isinstance(v, dict):
                    ext = v.get("external") or {}
                    ext_tmpl = (ext.get("template") if isinstance(ext, dict) else None) or v.get("externalVolumeTemplate")
                    if isinstance(ext_tmpl, dict) and ("storageClassName" in ext_tmpl or "storage_class_name" in ext_tmpl):
                        errors.append(
                            f"{path}:{obj_line(ext_tmpl, cur_loc)}: Removed v1.0 field `storageClassName`/`storage_class_name` on external volume; use `externalVolumeClass: {{name: ...}}` in v1.1.x."
                        )
        # Check MicroVM 128 MiB minimum actor memory when selector targets microvm
        ws = doc.get("workerSelector") or {}
        ws_labels = ws.get("matchLabels") if isinstance(ws, dict) else {}
        targets_microvm = isinstance(ws_labels, dict) and any(
            "microvm" in str(val).lower() for val in ws_labels.values()
        )
        res_top = doc.get("resources") or {}
        lim_top = res_top.get("limits") if isinstance(res_top, dict) else {}
        if targets_microvm and isinstance(lim_top, dict) and "memoryBytes" in lim_top:
            try:
                mb = int(str(lim_top["memoryBytes"]))
                if mb < 134217728:
                    errors.append(
                        f"{path}:{key_line(lim_top, 'memoryBytes', cur_loc)}: MicroVM ActorTemplate `resources.limits.memoryBytes` ({mb}) is below the 128 MiB (134217728) minimum."
                    )
            except ValueError:
                pass

        containers = doc.get("containers") or []
        if isinstance(containers, list):
            seen_c: Set[int] = set()
            for c in containers[:200]:
                if not isinstance(c, dict) or id(c) in seen_c:
                    continue
                seen_c.add(id(c))
                c_loc = obj_line(c, cur_loc)
                if "readyz" in c:
                    errors.append(f"{path}:{key_line(c, 'readyz', c_loc)}: Obsolete ActorTemplate container field `readyz`; use `wakeupProbe` in Agent Substrate v1.1.x.")
                if "image" in c:
                    check_image(errors, path, key_line(c, "image", c_loc), c["image"])
                res = c.get("resources")
                if isinstance(res, dict) and _dict_contains_key(res, "nvidia.com/gpu", set(), [5000]):
                    errors.append(f"{path}:{key_line(c, 'resources', c_loc)}: GPU passthrough (`nvidia.com/gpu`) is unsupported in Agent Substrate Actor containers.")
                # Mirror ValidateMountPath & ValidateNestedMountPaths (L6)
                valid_mounts: List[Tuple[int, str]] = []
                vms = c.get("volumeMounts") or []
                if isinstance(vms, list):
                    for vm in vms[:200]:
                        if isinstance(vm, dict) and "mountPath" in vm:
                            mloc = key_line(vm, "mountPath", c_loc)
                            clean_mp = check_mount(errors, path, mloc, vm["mountPath"])
                            if clean_mp is not None:
                                valid_mounts.append((mloc, clean_mp))
                for idx_a, (loc_a, mp_a) in enumerate(valid_mounts):
                    for idx_b, (loc_b, mp_b) in enumerate(valid_mounts):
                        if idx_a != idx_b and mp_b.startswith(mp_a + "/"):
                            errors.append(
                                f"{path}:{loc_b}: Nested volume mountPath `{mp_b}` inside `{mp_a}`; Agent Substrate forbids mounting a volume inside another volume."
                            )
                            break
                evs = c.get("env") or []
                if isinstance(evs, list):
                    seen_ev: Set[int] = set()
                    for ev in evs[:500]:
                        if isinstance(ev, dict) and id(ev) not in seen_ev:
                            seen_ev.add(id(ev))
                            check_env_secret(errors, warnings, path, key_line(ev, "value", obj_line(ev, c_loc)), str(ev.get("name", "")), ev.get("value"))
                cmd_list = c.get("command")
                if isinstance(cmd_list, list):
                    check_arg_secrets(errors, warnings, path, key_line(c, "command", c_loc), cmd_list[:500])
                args_list = c.get("args")
                if isinstance(args_list, list):
                    check_arg_secrets(errors, warnings, path, key_line(c, "args", c_loc), args_list[:500])

    if kind == "EgressPolicy":
        rules = doc.get("rules") or []
        if isinstance(rules, list):
            for r in rules[:200]:
                if not isinstance(r, dict):
                    continue
                for scheme in ("http", "https"):
                    blk = r.get(scheme)
                    if not isinstance(blk, dict):
                        continue
                    eff = blk.get("effects") or {}
                    rh_list = eff.get("replaceHeaders") if isinstance(eff, dict) else []
                    if not isinstance(rh_list, list):
                        continue
                    for rh in rh_list[:50]:
                        if not isinstance(rh, dict):
                            continue
                        rloc = obj_line(rh, cur_loc)
                        if "actorJwt" in rh and isinstance(rh["actorJwt"], dict):
                            aj = rh["actorJwt"]
                            if not aj.get("audiences"):
                                errors.append(f"{path}:{rloc}: EgressPolicy `actorJwt.audiences` must contain at least one audience.")
                            exp = aj.get("expirationSeconds")
                            if exp is not None:
                                try:
                                    exp_i = int(str(exp))
                                    if exp_i < 300 or exp_i > 3600:
                                        errors.append(f"{path}:{key_line(aj, 'expirationSeconds', rloc)}: EgressPolicy `actorJwt.expirationSeconds` ({exp_i}) must be between 300 and 3600.")
                                except ValueError:
                                    pass
                        if "tokenExchange" in rh and isinstance(rh["tokenExchange"], dict):
                            te = rh["tokenExchange"]
                            turl = str(te.get("tokenUrl", "")).strip()
                            if turl and not turl.startswith("https://"):
                                errors.append(f"{path}:{key_line(te, 'tokenUrl', rloc)}: EgressPolicy `tokenExchange.tokenUrl` (`{turl}`) must use `https://`.")
                            saj = te.get("subjectActorJwt")
                            if isinstance(saj, dict):
                                exp = saj.get("expirationSeconds")
                                if exp is not None:
                                    try:
                                        exp_i = int(str(exp))
                                        if exp_i < 300 or exp_i > 3600:
                                            errors.append(f"{path}:{key_line(saj, 'expirationSeconds', rloc)}: EgressPolicy `tokenExchange.subjectActorJwt.expirationSeconds` ({exp_i}) must be between 300 and 3600.")
                                    except ValueError:
                                        pass

    if kind in ("WorkerPool", "ComputeClass"):
        meta = doc.get("metadata") or {}
        m_name = str(meta.get("name", "")) if isinstance(meta, dict) else ""
        exempt_e2 = (kind == "ComputeClass") and bool(SYS_POOL_NAME_RE.search(m_name))
        walk_worker_infra(doc, kind, errors, warnings, path, cur_loc, exempt_e2=exempt_e2)

        if kind == "WorkerPool":
            spec = doc.get("spec") or {}
            if isinstance(spec, dict):
                sclasses = spec.get("sandboxClasses") or []
                is_microvm = isinstance(sclasses, list) and any(
                    isinstance(sc, dict) and str(sc.get("name", "")).strip().lower() == "microvm"
                    for sc in sclasses
                )
                if is_microvm:
                    wimg = str(spec.get("workerImage", ""))
                    if "ateworker-gvisor" in wimg:
                        errors.append(
                            f"{path}:{key_line(spec, 'workerImage', cur_loc)}: MicroVM WorkerPool uses gVisor image `{wimg}`; use `ateworker-microvm` instead."
                        )
                    if not _dict_contains_key(spec, "ate.dev/kvm", set(), [5000]):
                        warnings.append(
                            f"{path}:{cur_loc}: MicroVM WorkerPool does not explicitly request `ate.dev/kvm: 1` (required on KVM nodes; verify if `ate-controller` injects it or set it explicitly)."
                        )

        if kind == "ComputeClass":
            spec = doc.get("spec") or {}
            if isinstance(spec, dict):
                pd = spec.get("priorityDefaults") or {}
                nested = isinstance(pd, dict) and (pd.get("enableNestedVirtualization") is True or str(pd.get("enableNestedVirtualization", "")).lower() == "true")
                if not nested:
                    for pr in (spec.get("priorities") or []):
                        if isinstance(pr, dict) and (pr.get("enableNestedVirtualization") is True or str(pr.get("enableNestedVirtualization", "")).lower() == "true"):
                            nested = True
                            break
                npa = spec.get("nodePoolAutoCreation") or {}
                auto_create = isinstance(npa, dict) and (npa.get("enabled") is True or str(npa.get("enabled", "")).lower() == "true")
                has_min_cap = bool(spec.get("minimumCapacity")) or any(
                    isinstance(pr, dict) and bool(pr.get("minimumCapacity")) for pr in (spec.get("priorities") or [])
                )
                if nested and auto_create and not has_min_cap:
                    warnings.append(
                        f"{path}:{cur_loc}: Nested-virtualization ComputeClass enables `nodePoolAutoCreation` without `minimumCapacity`; because GKE NAP cannot see `ate.dev/kvm` on 0-node pools, pair it with `minimumCapacity.targetNodeCount: 1` or a Standby `CapacityBuffer`."
                    )
                # GKE 1.37 ComputeClass rejects quoted string values in linuxNodeConfig.sysctls
                nsc = (pd.get("nodeSystemConfig") if isinstance(pd, dict) else None) or {}
                lnc = (nsc.get("linuxNodeConfig") if isinstance(nsc, dict) else None) or {}
                sysctls = lnc.get("sysctls") if isinstance(lnc, dict) else None
                if isinstance(sysctls, dict):
                    for sk, sv in sysctls.items():
                        if isinstance(sv, str) and not sv.isdigit():
                            warnings.append(
                                f"{path}:{key_line(sysctls, sk, cur_loc)}: ComputeClass sysctl `{sk}` has non-integer value `{sv}`; GKE 1.37 requires unquoted integer values."
                            )


# ---------------------------------------------------------------------------
# Pure Python stdlib subset YAML parser (guaranteed monotonic progress on
# malformed flow brackets, bounded recursion depth, exact key line numbers).
# ---------------------------------------------------------------------------

def strip_yaml_comment(line: str) -> str:
    in_sq = False
    in_dq = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and in_dq and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq and (i == 0 or line[i - 1] in (" ", "\t")):
            return line[:i]
        i += 1
    return line


def flow_balance_delta(s: str) -> int:
    delta = 0
    in_sq = False
    in_dq = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and in_dq and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if s[i:i + 2] == "{{":
                end = s.find("}}", i + 2)
                if end != -1:
                    i = end + 2
                    continue
            if ch in ("{", "["):
                delta += 1
            elif ch in ("}", "]"):
                delta -= 1
        i += 1
    return delta


def parse_scalar(
    s: str,
    anchors: Dict[str, Any],
    line: int = 1,
    depth: int = 0,
    parse_errors: Optional[List[Tuple[int, str]]] = None,
) -> Any:
    s = s.strip()
    if not s:
        return ""
    if depth > MAX_NEST_DEPTH:
        return s

    anchor_name: Optional[str] = None
    m_anc = re.match(r'^&([A-Za-z0-9_-]+)(?:\s+(.*))?$', s)
    if m_anc:
        anchor_name = m_anc.group(1)
        s = (m_anc.group(2) or "").strip()
        if not s:
            return None

    if s.startswith("*") and re.match(r'^\*[A-Za-z0-9_-]+$', s):
        alias = s[1:]
        val = anchors.get(alias, UnknownAlias(s))
        if anchor_name:
            anchors[anchor_name] = val
        return val

    if (s.startswith("{") and "}" in s) or (s.startswith("[") and "]" in s) or s.startswith(("{", "[")):
        val, end_pos = _parse_flow_node(s, 0, anchors, line=line, depth=depth + 1, parse_errors=parse_errors)
        if parse_errors is not None and s[end_pos:].strip():
            parse_errors.append((line, "Malformed YAML flow mapping/sequence (unexpected trailing tokens after closing brace/bracket)."))
        if anchor_name:
            anchors[anchor_name] = val
        return val

    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        try:
            val = json.loads(s)
        except Exception:
            val = inner.replace('\\"', '"').replace("\\\\", "\\")
    elif len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        val = s[1:-1].replace("''", "'")
    else:
        low = s.lower()
        if low == "true":
            val = True
        elif low == "false":
            val = False
        elif low in ("null", "~"):
            val = None
        else:
            val = s

    if anchor_name:
        anchors[anchor_name] = val
    return val


def _skip_ws(s: str, i: int) -> int:
    n = len(s)
    while i < n and s[i] in (" ", "\t", "\n", "\r"):
        i += 1
    return i


def _parse_flow_node(
    s: str,
    i: int,
    anchors: Dict[str, Any],
    line: int = 1,
    depth: int = 0,
    parse_errors: Optional[List[Tuple[int, str]]] = None,
) -> Tuple[Any, int]:
    """Parse YAML flow node with strict monotonic index progress & malformed-bracket reporting (F6, F10)."""
    n = len(s)
    i = _skip_ws(s, i)
    if i >= n or depth > MAX_NEST_DEPTH:
        return None, n

    anchor_name: Optional[str] = None
    if s[i] == "&":
        m = re.match(r'&([A-Za-z0-9_-]+)', s[i:])
        if m:
            anchor_name = m.group(1)
            i = _skip_ws(s, i + m.end())

    if i < n and s[i] == "{":
        i += 1
        d = LineDict(line=line)
        closed = False
        while i < n:
            i = _skip_ws(s, i)
            if i >= n:
                break
            if s[i] == "}":
                i += 1
                closed = True
                break
            # F10/F6: mismatched closer `]` inside `{...}` -> bail out cleanly and record syntax error!
            if s[i] == "]":
                if parse_errors is not None:
                    parse_errors.append((line, "Malformed YAML flow mapping (mismatched `]` inside `{...}`)."))
                closed = True
                break
            if s[i] == ",":
                i += 1
                continue
            start_i = i
            k, i = _parse_flow_key(s, i)
            i = _skip_ws(s, i)
            if i < n and s[i] == ":":
                i += 1
                v, i = _parse_flow_node(s, i, anchors, line=line, depth=depth + 1, parse_errors=parse_errors)
                if k == "<<" and isinstance(v, dict):
                    for mk, mv in v.items():
                        if mk not in d:
                            d.set_with_line(mk, mv, line)
                else:
                    d.set_with_line(str(k), v, line)
            elif k:
                d.set_with_line(str(k), None, line)
            i = _skip_ws(s, i)
            if i < n and s[i] == ",":
                i += 1
            # F10 hard guarantee: always advance index
            if i <= start_i:
                i = start_i + 1
                break
        if not closed and parse_errors is not None:
            parse_errors.append((line, "Malformed YAML flow mapping (unclosed `{`)."))
        if anchor_name:
            anchors[anchor_name] = d
        return d, i

    if i < n and s[i] == "[":
        i += 1
        arr: List[Any] = []
        closed = False
        while i < n:
            i = _skip_ws(s, i)
            if i >= n:
                break
            if s[i] == "]":
                i += 1
                closed = True
                break
            # F10/F6: mismatched closer `}` inside `[...]` -> bail out cleanly and record syntax error!
            if s[i] == "}":
                if parse_errors is not None:
                    parse_errors.append((line, "Malformed YAML flow sequence (mismatched `}` inside `[...]`)."))
                closed = True
                break
            if s[i] == ",":
                i += 1
                continue
            start_i = i
            v, i = _parse_flow_node(s, i, anchors, line=line, depth=depth + 1, parse_errors=parse_errors)
            arr.append(v)
            i = _skip_ws(s, i)
            if i < n and s[i] == ",":
                i += 1
            if i <= start_i:
                i = start_i + 1
                break
        if not closed and parse_errors is not None:
            parse_errors.append((line, "Malformed YAML flow sequence (unclosed `[`)."))
        if anchor_name:
            anchors[anchor_name] = arr
        return arr, i

    if s[i] == '"':
        j = i + 1
        while j < n:
            if s[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if s[j] == '"':
                j += 1
                break
            j += 1
        val = parse_scalar(s[i:j], anchors, line=line, depth=depth + 1, parse_errors=parse_errors)
        if anchor_name:
            anchors[anchor_name] = val
        return val, j

    if s[i] == "'":
        j = i + 1
        while j < n:
            if s[j] == "'" and j + 1 < n and s[j + 1] == "'":
                j += 2
                continue
            if s[j] == "'":
                j += 1
                break
            j += 1
        val = parse_scalar(s[i:j], anchors, line=line, depth=depth + 1, parse_errors=parse_errors)
        if anchor_name:
            anchors[anchor_name] = val
        return val, j

    j = i
    while j < n:
        if s[j:j + 2] == "{{":
            end = s.find("}}", j + 2)
            if end != -1:
                j = end + 2
                continue
        if s[j] in (",", "}", "]"):
            break
        j += 1
    if j == i:
        return None, i + 1
    val = parse_scalar(s[i:j], anchors, line=line, depth=depth + 1, parse_errors=parse_errors)
    if anchor_name:
        anchors[anchor_name] = val
    return val, j


def _parse_flow_key(s: str, i: int) -> Tuple[str, int]:
    n = len(s)
    i = _skip_ws(s, i)
    if i < n and s[i] in ('"', "'"):
        q = s[i]
        j = i + 1
        while j < n:
            if q == '"' and s[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if s[j] == q:
                j += 1
                break
            j += 1
        return str(parse_scalar(s[i:j], {})), j
    j = i
    while j < n and s[j] not in (":", ",", "}", "]"):
        j += 1
    return s[i:j].strip(), j


def split_key_value(content: str) -> Optional[Tuple[str, str]]:
    in_sq = False
    in_dq = False
    n = len(content)
    i = 0
    while i < n:
        ch = content[i]
        if ch == "\\" and in_dq and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if content[i:i + 2] == "{{":
                end = content.find("}}", i + 2)
                if end != -1:
                    i = end + 2
                    continue
            if ch == ":" and (i + 1 == n or content[i + 1] in (" ", "\t")):
                k = content[:i].strip()
                if (len(k) >= 2 and k[0] == '"' and k[-1] == '"') or (len(k) >= 2 and k[0] == "'" and k[-1] == "'"):
                    k = k[1:-1]
                return k, content[i + 1:].strip()
        i += 1
    return None


BLOCK_SCALAR_RE = re.compile(r'^([|>])([+-]?)(\d*)$')


def _is_unclosed_quoted_scalar(val: str) -> Optional[str]:
    """Return opening quote char (`"` or `'`) if `val` starts a multi-line quoted scalar not closed on the same line."""
    if not val or val[0] not in ('"', "'"):
        return None
    q = val[0]
    j = 1
    n = len(val)
    while j < n:
        if q == '"' and val[j] == "\\" and j + 1 < n:
            j += 2
            continue
        if q == "'" and val[j] == "'" and j + 1 < n and val[j + 1] == "'":
            j += 2
            continue
        if val[j] == q:
            return None
        j += 1
    return q


def preprocess_yaml_lines(doc_lines: List[Tuple[int, str]]) -> List[Tuple[int, int, str, Optional[str]]]:
    items: List[Tuple[int, int, str, Optional[str]]] = []
    idx = 0
    total = len(doc_lines)
    while idx < total:
        lineno, raw_line = doc_lines[idx]
        expanded = raw_line.replace("\t", "  ")
        stripped = strip_yaml_comment(expanded)
        if not stripped.strip():
            idx += 1
            continue

        indent = len(stripped) - len(stripped.lstrip(" "))
        content = stripped.strip()

        # F6: Skip standalone template placeholder lines (`${VALIDATE_EXISTING_FILE_PATH_ARG}`, `{{...}}`)
        # so upstream `demos/*-template.yaml.tmpl` files parse completely through `volumes: - durableDir: {}`.
        if STANDALONE_PLACEHOLDER_RE.match(content):
            idx += 1
            continue

        # L6e: Fold YAML explicit complex key `? key\n: value` into `key: value`
        if content == "?" or content.startswith("? "):
            ckey = content[2:].strip() if content.startswith("? ") else ""
            if idx + 1 < total:
                _, nraw = doc_lines[idx + 1]
                nexp = nraw.replace("\t", "  ")
                nstrip = strip_yaml_comment(nexp)
                nind = len(nstrip) - len(nstrip.lstrip(" "))
                nc = nstrip.strip()
                if nind == indent and (nc == ":" or nc.startswith(": ")):
                    cval = nc[2:].strip() if nc.startswith(": ") else ""
                    items.append((lineno, indent, f"{ckey or '_key'}: {cval}".rstrip(), None))
                    idx += 2
                    continue
            items.append((lineno, indent, f"{ckey or '_key'}:", None))
            idx += 1
            continue

        bs_match = None
        kv = split_key_value(content)
        if kv is not None:
            bs_val_clean = re.sub(r'^&[A-Za-z0-9_-]+\s+', '', kv[1]).strip()
            bs_match = BLOCK_SCALAR_RE.match(bs_val_clean)
        elif re.match(r'^-\s+(?:&[A-Za-z0-9_-]+\s+)?[|>][+-]?\d*$', content):
            bs_val_clean = re.sub(r'^-\s+(?:&[A-Za-z0-9_-]+\s+)?', '', content).strip()
            bs_match = BLOCK_SCALAR_RE.match(bs_val_clean)

        if bs_match:
            style = bs_match.group(1)
            idx += 1
            scalar_lines: List[str] = []
            block_indent: Optional[int] = None
            while idx < total:
                _, sraw = doc_lines[idx]
                sexp = sraw.replace("\t", "  ")
                if not sexp.strip():
                    scalar_lines.append("")
                    idx += 1
                    continue
                sind = len(sexp) - len(sexp.lstrip(" "))
                if sind <= indent:
                    break
                if block_indent is None:
                    block_indent = sind
                scalar_lines.append(sexp[block_indent:] if len(sexp) >= block_indent else sexp.lstrip(" "))
                idx += 1
            while scalar_lines and scalar_lines[-1] == "":
                scalar_lines.pop()
            joined = ("\n" if style == "|" else " ").join(scalar_lines)
            items.append((lineno, indent, content, joined))
            continue

        # Multi-line flow collection `{...}` / `[...]` (with bounded lookahead so malformed input can't stall)
        depth = flow_balance_delta(content)
        if depth > 0:
            parts = [content]
            idx += 1
            joined_count = 0
            while idx < total and depth > 0 and joined_count < 200:
                _, fline = doc_lines[idx]
                fc = strip_yaml_comment(fline).strip()
                if fc and not STANDALONE_PLACEHOLDER_RE.match(fc):
                    parts.append(fc)
                    depth += flow_balance_delta(fc)
                    joined_count += 1
                idx += 1
            items.append((lineno, indent, " ".join(parts), None))
            continue

        # Multi-line quoted scalar (`value: "line1\n  line2"`) (F12)
        q_open = _is_unclosed_quoted_scalar(kv[1]) if (kv is not None and kv[1]) else None
        if q_open is not None:
            parts = [content]
            idx += 1
            joined_count = 0
            while idx < total and joined_count < 200:
                _, qraw = doc_lines[idx]
                qc = qraw.strip()
                parts.append(qc)
                idx += 1
                joined_count += 1
                if _is_unclosed_quoted_scalar(q_open + " ".join(parts[1:])) is None:
                    break
            items.append((lineno, indent, " ".join(parts), None))
            continue

        # Multi-line plain scalar continuation (F12, F17): covers both `key: val\n  cont` AND `- val\n  cont`
        is_plain_kv = kv is not None and bool(kv[1]) and not kv[1].startswith(("{", "[", '"', "'", "&", "*"))
        is_plain_seq = kv is None and content.startswith("- ") and bool(content[2:].strip()) and not content[2:].strip().startswith(("{", "[", '"', "'", "&", "*"))
        if is_plain_kv or is_plain_seq:
            parts = [content]
            idx += 1
            while idx < total:
                # Peek past blank lines to handle YAML plain-scalar folded paragraphs
                peek = idx
                while peek < total and not strip_yaml_comment(doc_lines[peek][1].replace("\t", "  ")).strip():
                    peek += 1
                if peek >= total:
                    break
                _, nraw = doc_lines[peek]
                nexp = nraw.replace("\t", "  ")
                nstrip = strip_yaml_comment(nexp)
                nind = len(nstrip) - len(nstrip.lstrip(" "))
                nc = nstrip.strip()
                if STANDALONE_PLACEHOLDER_RE.match(nc):
                    idx = peek + 1
                    continue
                if nind <= indent or nc == "-" or nc.startswith("- ") or split_key_value(nc) is not None:
                    break
                parts.append(nc)
                idx = peek + 1
            items.append((lineno, indent, " ".join(parts), None))
            continue

        items.append((lineno, indent, content, None))
        idx += 1
    return items


def parse_yaml_block(
    items: List[Tuple[int, int, str, Optional[str]]],
    idx: int,
    min_indent: int,
    anchors: Dict[str, Any],
    depth: int = 0,
    parse_errors: Optional[List[Tuple[int, str]]] = None,
) -> Tuple[Any, int]:
    total = len(items)
    if idx >= total:
        return None, idx
    if depth > MAX_NEST_DEPTH:
        # L6: Skip deeply nested valid third-party CRD subtrees cleanly instead of leaving unparsed tail errors!
        while idx < total and items[idx][1] >= min_indent:
            idx += 1
        return None, idx
    first_line, first_ind, first_content, first_bs = items[idx]
    if first_ind < min_indent:
        return None, idx

    if first_content.startswith(("{", "[")) and split_key_value(first_content) is None:
        return parse_scalar(first_content, anchors, line=first_line, depth=depth + 1, parse_errors=parse_errors), idx + 1

    if first_content == "-" or first_content.startswith("- "):
        seq: List[Any] = []
        seq_ind = first_ind
        while idx < total:
            cur_line, ind, content, bs = items[idx]
            if ind != seq_ind or not (content == "-" or content.startswith("- ")):
                break
            rest = content[2:].strip() if content.startswith("- ") else ""
            if bs is not None and not split_key_value(rest):
                seq.append(bs)
                idx += 1
                continue
            if not rest or re.match(r'^&[A-Za-z0-9_-]+$', rest):
                anc = rest[1:] if rest.startswith("&") else None
                idx += 1
                child, idx = parse_yaml_block(items, idx, seq_ind + 1, anchors, depth=depth + 1, parse_errors=parse_errors)
                if anc:
                    anchors[anc] = child
                seq.append(child)
                continue
            kv = split_key_value(rest)
            if kv is not None and not rest.startswith(("{", "[")):
                item_dict = LineDict(line=cur_line)
                k, v_str = kv
                idx += 1
                if bs is not None:
                    val: Any = bs
                elif not v_str or re.match(r'^&[A-Za-z0-9_-]+$', v_str):
                    anc = v_str[1:] if v_str.startswith("&") else None
                    val, idx = parse_yaml_block(items, idx, seq_ind + 1, anchors, depth=depth + 1, parse_errors=parse_errors)
                    if anc:
                        anchors[anc] = val
                else:
                    val = parse_scalar(v_str, anchors, line=cur_line, depth=depth + 1, parse_errors=parse_errors)
                # Support `- <<: *base` sequence merge key (F17)
                if k == "<<" and isinstance(val, dict):
                    for mk, mv in val.items():
                        item_dict.set_with_line(mk, mv, cur_line)
                else:
                    item_dict.set_with_line(k, val, cur_line)
                if idx < total and items[idx][1] > seq_ind:
                    more, idx = parse_yaml_mapping(items, idx, items[idx][1], anchors, base_dict=item_dict, depth=depth, parse_errors=parse_errors)
                    item_dict = more
                seq.append(item_dict)
                continue
            seq.append(parse_scalar(rest, anchors, line=cur_line, depth=depth + 1, parse_errors=parse_errors))
            idx += 1
        return seq, idx

    # F12: Plain scalar block starting on next line (`value:\n  sk-proj-...`)
    if split_key_value(first_content) is None:
        parts = [first_content]
        idx += 1
        while idx < total:
            _, nind, nc, _ = items[idx]
            if nind < first_ind or nc == "-" or nc.startswith("- ") or split_key_value(nc) is not None:
                break
            parts.append(nc)
            idx += 1
        return parse_scalar(" ".join(parts), anchors, line=first_line, depth=depth + 1, parse_errors=parse_errors), idx

    return parse_yaml_mapping(items, idx, first_ind, anchors, depth=depth, parse_errors=parse_errors)


def parse_yaml_mapping(
    items: List[Tuple[int, int, str, Optional[str]]],
    idx: int,
    map_ind: int,
    anchors: Dict[str, Any],
    base_dict: Optional[LineDict] = None,
    depth: int = 0,
    parse_errors: Optional[List[Tuple[int, str]]] = None,
) -> Tuple[LineDict, int]:
    total = len(items)
    d = base_dict if base_dict is not None else LineDict(line=items[idx][0] if idx < total else 1)
    if depth > MAX_NEST_DEPTH:
        while idx < total and items[idx][1] >= map_ind:
            idx += 1
        return d, idx
    while idx < total:
        cur_line, ind, content, bs = items[idx]
        if ind != map_ind:
            break
        if content == "-" or content.startswith("- "):
            break
        kv = split_key_value(content)
        if kv is None:
            # F6: Stop cleanly on unexpected non-key line so main() reports unparsed trailing YAML
            break
        k, v_str = kv
        idx += 1
        if bs is not None:
            val: Any = bs
        elif not v_str or re.match(r'^&[A-Za-z0-9_-]+$', v_str):
            anc = v_str[1:] if v_str.startswith("&") else None
            if idx < total and (items[idx][1] > map_ind or (items[idx][1] == map_ind and (items[idx][2] == "-" or items[idx][2].startswith("- ")))):
                child_min = items[idx][1]
                val, idx = parse_yaml_block(items, idx, child_min, anchors, depth=depth + 1, parse_errors=parse_errors)
            else:
                val = None
            if anc:
                anchors[anc] = val
        else:
            val = parse_scalar(v_str, anchors, line=cur_line, depth=depth + 1, parse_errors=parse_errors)

        if k == "<<" and isinstance(val, dict):
            for mk, mv in val.items():
                if mk not in d:
                    d.set_with_line(mk, mv, cur_line)
        else:
            d.set_with_line(k, val, cur_line)
    return d, idx


def split_yaml_docs(text: str) -> List[Tuple[int, List[Tuple[int, str]]]]:
    docs: List[Tuple[int, List[Tuple[int, str]]]] = []
    cur: List[Tuple[int, str]] = []
    start_line = 1
    for idx, line in enumerate(text.splitlines(), start=1):
        if re.match(r'^---(?:\s|$)', line) or re.match(r'^\.\.\.(?:\s|$)', line):
            if cur:
                docs.append((start_line, cur))
                cur = []
            start_line = idx + 1
        else:
            cur.append((idx, line))
    if cur:
        docs.append((start_line, cur))
    return docs


def main():
    if len(sys.argv) < 2:
        print("Usage: bash ate_validate.sh <file-or-dir> [...]", file=sys.stderr)
        sys.exit(2)

    files: List[Tuple[str, bool]] = []
    errors: List[str] = []
    warnings: List[str] = []
    had_dir_target = False

    for target in sys.argv[1:]:
        if os.path.isdir(target):
            had_dir_target = True
            for root, dirs, names in os.walk(target):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_WALK_DIRS)
                for name in sorted(names):
                    if name in SKIP_DIR_JSON_NAMES or SKIP_DIR_JSON_RE.match(name):
                        continue
                    if name.startswith(".") and name.lower().endswith(".json"):
                        continue
                    if name.endswith((".yaml", ".yml", ".yaml.tmpl", ".yml.tmpl", ".json")):
                        fp = os.path.join(root, name)
                        # L5: Skip non-regular files (FIFOs, /dev/zero, sockets) cleanly during directory walks!
                        try:
                            st = os.stat(fp)
                            if not stat.S_ISREG(st.st_mode):
                                continue
                        except OSError:
                            continue
                        files.append((fp, True))
        elif os.path.exists(target) or os.path.islink(target):
            files.append((target, False))
        else:
            print(f"[ERROR] Path not found: {target}")
            sys.exit(2)

    if not files and not had_dir_target:
        print("[ERROR] No YAML or JSON manifest files found in provided paths.")
        sys.exit(2)

    validated_count = 0
    for path, from_dir_scan in files:
        if os.path.islink(path) and not os.path.exists(path):
            errors.append(f"{path}:0: Broken symlink or unreadable file.")
            validated_count += 1
            continue
        try:
            st = os.stat(path)
            if not stat.S_ISREG(st.st_mode):
                if from_dir_scan:
                    continue
                errors.append(f"{path}:0: Not a regular file (FIFO, device, or socket skipped).")
                validated_count += 1
                continue
            if st.st_size > MAX_FILE_BYTES:
                if from_dir_scan:
                    continue
                errors.append(f"{path}:0: File exceeds 10 MB static validator size limit.")
                validated_count += 1
                continue
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                raw = fh.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                if from_dir_scan:
                    continue
                errors.append(f"{path}:0: File exceeds 10 MB static validator size limit.")
                validated_count += 1
                continue
        except OSError as exc:
            errors.append(f"{path}:0: Could not read file ({exc.strerror or exc}).")
            validated_count += 1
            continue

        if raw.startswith("\ufeff"):
            raw = raw.lstrip("\ufeff")

        stripped = raw.lstrip()
        is_json_ext = path.lower().endswith(".json")
        if is_json_ext or stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                validated_count += 1
                if isinstance(parsed, list):
                    for item in parsed[:500]:
                        validate_doc(errors, warnings, path, item, loc=1)
                else:
                    validate_doc(errors, warnings, path, parsed, loc=1)
                continue
            except (json.JSONDecodeError, RecursionError) as exc:
                if is_json_ext:
                    # L6: Skip JSONC tooling files with `//` or `/*` comments during directory scans
                    if from_dir_scan and isinstance(exc, json.JSONDecodeError) and re.search(r'(?:^|\s)(?://|/\*)', raw):
                        continue
                    validated_count += 1
                    if isinstance(exc, RecursionError):
                        errors.append(f"{path}:1: Invalid JSON (nesting depth exceeds parser limit).")
                    else:
                        errors.append(f"{path}:{exc.lineno}: Invalid JSON syntax ({exc.msg}).")
                    continue

        # L6d: Skip Helm template source files during directory scans
        if from_dir_scan and HELM_DIRECTIVE_RE.search(raw):
            continue

        validated_count += 1
        for _, doc_lines in split_yaml_docs(raw):
            logical = preprocess_yaml_lines(doc_lines)
            if not logical:
                continue
            anchors: Dict[str, Any] = {}
            parse_errors: List[Tuple[int, str]] = []
            parsed_doc, end_idx = parse_yaml_block(logical, 0, logical[0][1], anchors, parse_errors=parse_errors)
            for err_line, err_msg in parse_errors:
                errors.append(f"{path}:{err_line}: {err_msg}")
            if end_idx < len(logical):
                errors.append(
                    f"{path}:{logical[end_idx][0]}: Unparsed YAML content starting here (indentation or syntax error)."
                )
                # Still scan unparsed tail lines for high-confidence secrets so syntax glitches cannot hide credentials
                for t_line, _, t_content, t_bs in logical[end_idx:]:
                    t_txt = t_bs if t_bs is not None else t_content
                    if detect_high_conf_secret(t_txt):
                        errors.append(
                            f"{path}:{t_line}: Literal credential detected in unparsed YAML tail; inject secrets out of band via EgressPolicy (`ate-secret://`)."
                        )
            if isinstance(parsed_doc, list):
                for item in parsed_doc[:500]:
                    validate_doc(errors, warnings, path, item, loc=obj_line(item, logical[0][0]))
            else:
                validate_doc(errors, warnings, path, parsed_doc, loc=obj_line(parsed_doc, logical[0][0]))

    for w in warnings:
        print(f"[WARN]  {w}")
    for e in errors:
        print(f"[ERROR] {e}")

    print(f"\nValidated {validated_count} file(s): {len(errors)} error(s), {len(warnings)} warning(s).")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
