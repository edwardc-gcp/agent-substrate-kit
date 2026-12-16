"""Safe file/kustomize reading, variable expansion, and ate-setup config inspection.

Pure Python 3 stdlib (3.8+). Always verifies S_ISREG before opening files so FIFOs
or device nodes can never block the hook, and caps directory/kustomize walks.
"""

import json
import os
import re
import stat
import time
from typing import Dict, List, Optional, Set, Tuple

SKIP_WALK_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__",
    "vendor", ".tox", "dist", "build",
}
CMD_WHICH_RE = re.compile(
    r"^(?:\$\(\s*(?:command\s+-v|which)\s+([^\s)]+)\s*\)|`\s*(?:command\s+-v|which)\s+([^\s`]+)\s*`)$"
)
_ECHO_SUBST_RE = re.compile(
    r"^(?:\$\(\s*echo\s+([^)|&;<>`]+?)\s*\)|`\s*echo\s+([^`|&;<>]+?)\s*`)$"
)
_KUST_BLOCK_ITEM_RE = re.compile(r"^\s*-\s+[\"']?([^\s#\"',\]\[]+)[\"']?", re.MULTILINE)
_KUST_FLOW_LIST_RE = re.compile(
    r"^\s*(?:resources|bases|components|patches|patchesStrategicMerge|configurations)\s*:\s*\[([^\]]*)\]",
    re.MULTILINE,
)
_REMOTE_REF_RE = re.compile(r"^(?:https?://|git::|ssh://|github\.com/|gitlab\.com/)", re.IGNORECASE)


def expand_braces_simple(word: str) -> List[str]:
    """Linear-time single-level brace expansion (O(1) bailout on unclosed `{a,a,...`)."""
    if "{" not in word or "}" not in word or len(word) > 1024:
        return [word]
    m = re.match(r"^([^{}]*)\{([^{}]+,[^{}]+)\}([^{}]*)$", word)
    if not m:
        return [word]
    pre, body, suf = m.group(1), m.group(2), m.group(3)
    return [pre + part + suf for part in body.split(",") if part]


def expand_vars_in_str(s: str, env_vars: Dict[str, str], cwd: str = "") -> str:
    if "$" not in s and "`" not in s:
        return s
    m_cw = CMD_WHICH_RE.match(s.strip())
    if m_cw:
        return m_cw.group(1) or m_cw.group(2)
    m_ec = _ECHO_SUBST_RE.match(s.strip())
    if m_ec:
        inner_e = (m_ec.group(1) or m_ec.group(2) or "").strip()
        if len(inner_e) >= 2 and inner_e[0] == inner_e[-1] and inner_e[0] in ("'", '"'):
            inner_e = inner_e[1:-1]
        if "$" not in inner_e:
            return inner_e

    eff_env = env_vars
    if cwd and "PWD" not in env_vars:
        eff_env = dict(env_vars)
        eff_env["PWD"] = cwd

    if "${" in s and "}" in s:
        def repl_braced(m):
            name, op, default = m.group(1), m.group(2), m.group(3)
            if name in eff_env and (eff_env[name] or op == "-"):
                return eff_env[name]
            return default
        s = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:?-)([^{}]*)\}", repl_braced, s)

    if not eff_env:
        return s
    return re.sub(
        r"\$\{([A-Za-z_0-9]+)\}|\$([A-Za-z_][A-Za-z0-9_]*|[0-9])",
        lambda m: eff_env.get(m.group(1) or m.group(2), m.group(0)),
        s,
    )


def expand_array_tokens(toks: List[str], arrays: Dict[str, List[str]], pos_args: Optional[List[str]] = None) -> List[str]:
    out: List[str] = []
    for t in toks:
        if pos_args and t in ("$@", "${@}", "$*", "${*}"):
            out.extend(pos_args)
            continue
        if arrays:
            m = re.match(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\[[@*]\]\}$", t)
            if m and m.group(1) in arrays:
                out.extend(arrays[m.group(1)])
                continue
        out.append(t)
    return out


def normalize_stdin_file(val: str) -> bool:
    return val in ("-", "/dev/stdin", "/proc/self/fd/0", "/dev/fd/0")


def resolve_path(path_str: str, cwd: str, env_vars: Dict[str, str]) -> str:
    expanded = os.path.expanduser(expand_vars_in_str(path_str, env_vars, cwd=cwd))
    if not os.path.isabs(expanded):
        expanded = os.path.normpath(os.path.join(cwd or os.getcwd(), expanded))
    return expanded


def is_regular_file_safe(path: str) -> Tuple[bool, int]:
    """Check S_ISREG before opening so FIFOs/devices never block the hook."""
    try:
        st = os.stat(path)
        return stat.S_ISREG(st.st_mode), st.st_size
    except OSError:
        return False, 0


def _parse_kustomize_refs(ktxt: str) -> Tuple[List[str], bool]:
    refs = [m.group(1).strip() for m in _KUST_BLOCK_ITEM_RE.finditer(ktxt) if m.group(1).strip()]
    for m_fl in _KUST_FLOW_LIST_RE.finditer(ktxt):
        refs.extend(p.strip().strip("'\"") for p in m_fl.group(1).split(",") if p.strip().strip("'\""))
    local_refs: List[str] = []
    has_remote = False
    for r in refs:
        if _REMOTE_REF_RE.match(r):
            has_remote = True
        else:
            local_refs.append(r)
    return local_refs, has_remote


def read_ref_content(
    path_str: str,
    cwd: str,
    env_vars: Dict[str, str],
    virtual_files: Dict[str, str],
    max_bytes: int = 1572864,
    allow_dir: bool = False,
    deadline: Optional[float] = None,
) -> Tuple[Optional[str], bool, bool]:
    """Return (content_or_None, exists_or_virtual, too_large_or_unreadable)."""
    if not path_str or "$" in expand_vars_in_str(path_str, env_vars, cwd=cwd):
        return None, False, False
    resolved = resolve_path(path_str, cwd, env_vars)
    if resolved in virtual_files:
        return virtual_files[resolved][:max_bytes], True, False
    if not os.path.exists(resolved):
        return None, False, False

    is_reg, fsize = is_regular_file_safe(resolved)
    if is_reg:
        read_limit = min(262144, max_bytes) if fsize > max_bytes else max_bytes
        try:
            with open(resolved, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read(read_limit), True, (fsize > max_bytes)
        except OSError:
            return None, True, True

    if not (allow_dir and os.path.isdir(resolved)):
        return None, True, True  # FIFO/pipe/device -> unreadable

    chunks: List[str] = []
    total = count = dirs_visited = 0
    seen_paths: Set[str] = set()
    seen_kdirs: Set[str] = set()
    walk_deadline = min(deadline, time.monotonic() + 0.25) if deadline else (time.monotonic() + 0.25)
    truncated = False

    def add_file(fp: str):
        nonlocal total, count, truncated
        fp = os.path.normpath(fp)
        if fp in seen_paths or count >= 40 or total >= max_bytes:
            return
        seen_paths.add(fp)
        ok_reg, sz = is_regular_file_safe(fp)
        if not ok_reg:
            truncated = True
            return
        if sz > 524288:
            truncated = True
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                data = fh.read(min(131072, max_bytes - total))
            chunks.append(data)
            total += len(data)
            count += 1
        except OSError:
            truncated = True

    def inspect_kustomize_dir(kdir: str, kdepth: int = 0):
        nonlocal truncated
        kdir = os.path.normpath(kdir)
        if kdir in seen_kdirs or count >= 40 or total >= max_bytes or time.monotonic() > walk_deadline:
            return
        if kdepth > 5:
            truncated = True
            return
        seen_kdirs.add(kdir)
        for kname in ("kustomization.yaml", "kustomization.yml", "Kustomization"):
            kfp = os.path.join(kdir, kname)
            if not os.path.exists(kfp):
                continue
            k_reg, k_sz = is_regular_file_safe(kfp)
            if not k_reg or k_sz > 65536:
                truncated = True
                continue
            try:
                with open(kfp, "r", encoding="utf-8", errors="replace") as fh:
                    ktxt = fh.read(32768)
            except OSError:
                truncated = True
                continue
            local_refs, has_remote = _parse_kustomize_refs(ktxt)
            if has_remote:
                truncated = True
            for ref_rel in local_refs:
                ref = os.path.normpath(os.path.join(kdir, ref_rel))
                if not os.path.exists(ref):
                    truncated = True
                    continue
                if is_regular_file_safe(ref)[0]:
                    add_file(ref)
                elif os.path.isdir(ref):
                    for sub in sorted(os.listdir(ref)):
                        if count >= 40 or total >= max_bytes:
                            truncated = True
                            break
                        if sub.endswith((".yaml", ".yml", ".json")):
                            add_file(os.path.join(ref, sub))
                    inspect_kustomize_dir(ref, kdepth + 1)

    stop_walk = False
    for root, dirs, names in os.walk(resolved):
        dirs_visited += 1
        if dirs_visited > 80 or count >= 40 or total >= max_bytes or time.monotonic() > walk_deadline:
            truncated = True
            break
        rel = os.path.relpath(root, resolved)
        rel_depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = [] if rel_depth >= 3 else sorted(d for d in dirs if d not in SKIP_WALK_DIRS)[:40]
        for name in sorted(names):
            if count >= 40 or total >= max_bytes or time.monotonic() > walk_deadline:
                truncated = stop_walk = True
                break
            if name.endswith((".yaml", ".yml", ".json")) or name == "Kustomization":
                add_file(os.path.join(root, name))
                if name in ("kustomization.yaml", "kustomization.yml", "Kustomization"):
                    inspect_kustomize_dir(root, 0)
        if stop_walk:
            break
    return ("\n".join(chunks), True, truncated)


def find_ate_dev_env(cwd: str, virtual_files: Dict[str, str]) -> Optional[str]:
    """Locate `.ate-dev-env.sh` from cwd up to git/go.mod repo root (max 6 levels)."""
    cur = os.path.normpath(cwd or os.getcwd())
    for _ in range(6):
        cand = os.path.join(cur, ".ate-dev-env.sh")
        if cand in virtual_files:
            return virtual_files[cand]
        ok_reg, sz = is_regular_file_safe(cand)
        if ok_reg and sz <= 131072:
            try:
                with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                    return fh.read(65536)
            except OSError:
                return None
        if os.path.exists(os.path.join(cur, ".git")) or os.path.exists(os.path.join(cur, "go.mod")):
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def content_enables_preview(content: str, label: str) -> Tuple[bool, str]:
    stripped = content.lstrip("\ufeff \t\r\n")
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            if isinstance(data, dict) and data.get("preview"):
                return True, f"ate-setup JSON config `{label}` enables server-side preview gate(s)"
            return False, ""
        except Exception:
            return True, f"ate-setup JSON config `{label}` could not be parsed to verify preview gates"

    m_inline = re.search(r'(?m)^\s*["\']?preview["\']?\s*:\s*([^\n#]+)', content)
    if m_inline:
        v = m_inline.group(1).strip().strip("'\"").strip().lower()
        if v not in ("", "[]", "{}", "null", "~", "false", "none"):
            return True, f"ate-setup config `{label}` enables server-side preview gate(s)"
    if re.search(r'(?m)^\s*["\']?preview["\']?\s*:\s*(?:#[^\n]*)?\n\s*-\s+\S', content):
        return True, f"ate-setup config `{label}` enables server-side preview gate(s)"
    return False, ""


def config_file_enables_preview(
    toks: List[str],
    env_vars: Dict[str, str],
    cwd: str,
    virtual_files: Dict[str, str],
    written_paths: Set[str],
    deadline: Optional[float] = None,
) -> Tuple[bool, str]:
    cfg_paths: List[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        if t in ("--config", "-c") and i + 1 < len(toks):
            cfg_paths.append(toks[i + 1])
            i += 2
            continue
        if t.startswith(("--config=", "-c=")):
            cfg_paths.append(t.split("=", 1)[1])
        i += 1
    if env_vars.get("ATE_CONFIG"):
        cfg_paths.append(env_vars["ATE_CONFIG"])

    for raw_p in cfg_paths:
        if not raw_p:
            continue
        if normalize_stdin_file(raw_p):
            return True, "ate-setup reading --config from stdin (cannot statically verify preview gates)"
        if "$" in expand_vars_in_str(raw_p, env_vars, cwd=cwd):
            return True, f"ate-setup config path `{raw_p}` contains unresolved variable (cannot verify preview gates)"
        resolved_p = resolve_path(raw_p, cwd, env_vars)
        content, exists, too_large = read_ref_content(raw_p, cwd, env_vars, virtual_files, deadline=deadline)
        if not exists:
            if resolved_p in written_paths:
                return True, f"ate-setup config `{raw_p}` is dynamically generated earlier in this command (cannot statically verify preview gates)"
            continue
        if content is None or too_large:
            return True, f"ate-setup config `{raw_p}` is unreadable or too large to verify preview gates"
        hit, msg = content_enables_preview(content, raw_p)
        if hit:
            return True, msg

    dev_env = find_ate_dev_env(cwd, virtual_files)
    if dev_env and re.search(r'(?m)^\s*(?:export\s+)?ATE_PREVIEW\s*=\s*[^\s#]+', dev_env):
        return True, ".ate-dev-env.sh sets ATE_PREVIEW"
    return False, ""
