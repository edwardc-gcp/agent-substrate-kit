"""Shell state tracking, wrapper expansion, local script inspection, and pipeline analysis.

Orchestrates `guard/lexer.py`, `guard/files.py`, and `guard/rules.py` to evaluate
arbitrary shell command strings within a bounded work budget.
"""

import re
from typing import Dict, List, Optional, Tuple

from guard.files import expand_vars_in_str, read_ref_content, resolve_path
from guard.lexer import (
    SimpleCommand,
    Token,
    WorkBudget,
    _BudgetExceeded,
    extract_local_functions,
    lex_shell,
)
from guard.rules import (
    Decision,
    MAKE_TEARDOWN_HINT_RE,
    SCRIPT_TARGETS,
    TARGET_BINARIES,
    TEARDOWN_SCRIPT_PATH_RE,
    body_mentions_substrate_k8s,
    evaluate_target_command,
)

# Strictly linear C-speed regexes (zero quadratic backtracking)
RELEVANT_KEYWORD_RE = re.compile(
    r"(?:kubectl|gcloud|gsutil|ate-setup|ATE_PREVIEW|ATE_CONFIG|cleanup-gcp|teardown|delete-kind-cluster|\b(?:bash|sh|zsh|source|watch|su|flock|parallel|tmux|kind|exec|alias)\b|\bgo\s+(?:-C\s+\S+\s+)?run\b|\.sh\b|\./[A-Za-z0-9_-]|[<>]\()",
    re.IGNORECASE,
)
SCRIPT_TARGET_RE = re.compile(
    r"(?:kubectl|gcloud|gsutil|ate-setup|ATE_PREVIEW|ATE_CONFIG|cleanup-gcp|teardown|delete-kind-cluster|\bkind\b|ate-system|ate\.dev|workerpool|sandboxconfig|substrate-)",
    re.IGNORECASE,
)
RISKY_SCRIPT_OP_RE = re.compile(
    r"\b(?:delete|revert|scale|replace|drain|resize|create-auto|remove-jwt-key|rm|rb|teardown|cleanup-gcp|preview|e2-|spot|preemptible|sandbox|extended|update|patch|rollout|prune|eval|exec|xargs|no-atenet-egress)\b|ATE_PREVIEW|ATE_CONFIG|\$[A-Za-z_{]|<<|`",
    re.IGNORECASE,
)
RISKY_LARGE_CMD_RE = re.compile(
    r"\b(?:delete|revert|scale|replace|drain|resize|create-auto|remove-jwt-key|rm|rb|teardown|cleanup-gcp|preview|e2-|spot|preemptible|sandbox|extended|update|patch|rollout|prune|eval|bash|sh|zsh|ssh|su|flock|watch|parallel|tmux|kind|no-atenet-egress)\b|ATE_PREVIEW|ATE_CONFIG",
    re.IGNORECASE,
)
ENV_ASSIGN_RAW_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
ENV_ASSIGN_TEXT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
ARRAY_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\+?)=\((.*)\)$", re.DOTALL)

INERT_COMMANDS = {
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "git",
    "cat", "tee", "head", "tail", "less", "more", "sed", "awk", "gawk", "mawk",
    "wc", "sort", "uniq", "cut", "tr", "jq", "yq", "diff", "cmp", "comm",
    "python", "python3", "node", "ruby", "perl", "php",
    "man", "help", "true", "false", "test", "[", "[[", ":",
    "export", "local", "readonly", "declare", "typeset", "set", "unset", "shopt",
    "cd", "pushd", "popd", "pwd", "mkdir", "rmdir", "touch", "cp", "mv", "ln", "ls", "stat", "chmod", "chown",
    "sleep", "date", "basename", "dirname", "realpath", "readlink", "which", "type",
    "shellcheck", "vim", "vi", "nvim", "nano", "emacs", "code", "bat", "nl", "od", "xxd", "hexdump", "file",
    "sha256sum", "sha1sum", "md5sum", "shasum", "cksum", "b2sum",
}
EXEC_WRAPPERS = {
    "sudo", "env", "command", "builtin", "exec", "time", "nice", "nohup",
    "timeout", "stdbuf", "ionice", "chrt", "setsid", "strace", "ltrace",
    "xargs", "direnv", "caffeinate", "taskset", "numactl",
}
SHELL_BINARIES = {"bash", "sh", "zsh", "dash", "ksh"}
SHELL_KEYWORDS = {"if", "then", "elif", "else", "fi", "do", "done", "until", "case", "esac", "!"}
WRAPPER_CMDS = SHELL_BINARIES | {"eval", "script", "ssh", "source", ".", "watch", "su", "flock", "parallel", "tmux"}
_FUNC_SKIP_NAMES = SHELL_KEYWORDS | INERT_COMMANDS


def _bin_base(tok: str) -> str:
    return tok.rsplit("/", 1)[-1].split("@", 1)[0].split(":", 1)[0].lower()


def _new_state(cwd: str = "") -> dict:
    return {
        "env": {}, "arrays": {}, "funcs": {}, "aliases": {}, "loops": {},
        "cwd": cwd, "k8s_ns": "", "vfiles": {}, "written_paths": set(), "pos_args": [],
    }


def _clone_state(state: dict, pos_args: Optional[List[str]] = None) -> dict:
    return {
        "env": dict(state["env"]),
        "arrays": {k: list(v) for k, v in state["arrays"].items()},
        "funcs": dict(state["funcs"]),
        "aliases": dict(state.get("aliases", {})),
        "loops": dict(state["loops"]),
        "cwd": state["cwd"],
        "k8s_ns": state["k8s_ns"],
        "vfiles": state["vfiles"],
        "written_paths": state.get("written_paths", set()),
        "pos_args": list(pos_args) if pos_args is not None else list(state.get("pos_args", [])),
    }


def _extract_echo_printf_args(bin_name: str, cmd_toks: List[str]) -> List[str]:
    raw_flags = [t for t in cmd_toks[1:] if t.startswith("-")]
    p_args = [t for t in cmd_toks[1:] if not t.startswith("-")]
    if bin_name == "printf" and len(p_args) >= 2 and "%" in p_args[0]:
        p_args = p_args[1:]
    if bin_name == "printf" or any("e" in f[1:] for f in raw_flags if not f.startswith("--")):
        p_args = [a.replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "\r") for a in p_args]
    return p_args


def _skip_flags(toks: List[str], j: int, val_flags: set) -> int:
    while j < len(toks) and toks[j].startswith("-"):
        f = toks[j]
        if f == "--":
            return j + 1
        j += 2 if ("=" not in f and f in val_flags and j + 1 < len(toks)) else 1
    return j


# --- Local Script Inspection & Wrapper Dispatch ---

def _inspect_script_content(
    content: Optional[str],
    exists: bool,
    too_large: bool,
    label: str,
    state: dict,
    budget: WorkBudget,
    depth: int,
    share_env: bool = False,
) -> Decision:
    """Inspect a local script without line-filtering drops; fast-skip benign scripts."""
    if not exists:
        return None
    if content is None or too_large:
        return ("force_ask", f"agent-substrate-kit warning: Referenced script `{label}` is too large or unreadable to verify statically; review before executing.")

    if share_env:
        extract_local_functions(content, state["funcs"], _FUNC_SKIP_NAMES)
        for line in content.splitlines():
            ls = line.strip()
            if not ls or ls.startswith("#"):
                continue
            if ls.startswith("export "):
                ls = ls[7:].strip()
            m_a = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", ls)
            if m_a:
                k, v = m_a.group(1), m_a.group(2).strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                else:
                    v = re.split(r"\s+#", v, maxsplit=1)[0].strip().strip("'\"")
                state["env"][k] = expand_vars_in_str(v, state["env"], cwd=state["cwd"])

    if not SCRIPT_TARGET_RE.search(content):
        for m_ch in re.finditer(r"(?:^|[;&|(\n])\s*(?:(?:bash|sh|zsh|source|\.)\s+|\./)([A-Za-z0-9_./-]+\.sh|[A-Za-z0-9_./-]+/[A-Za-z0-9_.-]+)", content):
            sub_ref = m_ch.group(1)
            c_txt, c_ex, c_tl = read_ref_content(sub_ref, state["cwd"], state["env"], state["vfiles"], deadline=budget.deadline)
            if c_ex:
                hit = _inspect_script_content(c_txt, c_ex, c_tl, sub_ref, state, budget, depth + 1, share_env=False)
                if hit:
                    return hit
        return None

    if not RISKY_SCRIPT_OP_RE.search(content):
        return None
    if len(content) > 262144:
        return ("force_ask", f"agent-substrate-kit warning: Referenced script `{label}` (>256 KB) contains Kubernetes/cloud operations and risky keywords; review manually before executing.")
    return analyze_shell(content, state=state, budget=budget, depth=depth + 1, share_env=share_env)


def _dispatch_inner_tokens(
    inner_toks: List[str],
    cmd_obj: SimpleCommand,
    upstream_text: str,
    upstream_heredocs: List[Tuple[str, bool]],
    upstream_last_cat: List[str],
    state: dict,
    budget: WorkBudget,
    depth: int,
) -> Decision:
    """Dispatch an inner argv slice directly without re-joining quotes."""
    if not inner_toks or depth > 6:
        if inner_toks and depth > 6 and RISKY_LARGE_CMD_RE.search(" ".join(inner_toks)):
            return ("force_ask", "agent-substrate-kit notice: Command nesting depth exceeds static analysis limit; review manually before running.")
        return None
    j = 0
    while j < len(inner_toks) and _bin_base(inner_toks[j]) in EXEC_WRAPPERS:
        j += 1
        while j < len(inner_toks) and inner_toks[j].startswith("-"):
            j += 1
    if j >= len(inner_toks):
        return None
    sub_toks = inner_toks[j:]
    lead = _bin_base(sub_toks[0])
    if lead in WRAPPER_CMDS:
        return _evaluate_shell_or_script(lead, sub_toks, SimpleCommand(), upstream_text, upstream_heredocs, [], upstream_last_cat, state, budget, depth + 1)
    if lead in TARGET_BINARIES or lead in SCRIPT_TARGETS:
        return evaluate_target_command(sub_toks, SimpleCommand(), upstream_text, upstream_heredocs, upstream_last_cat, state, budget, _CALLBACKS, depth=depth + 1)
    if len(sub_toks) == 1 and any(c in sub_toks[0] for c in (" ", ";", "|")):
        return analyze_shell(sub_toks[0], state=state, budget=budget, depth=depth + 1)
    return analyze_shell(" ".join(sub_toks), state=state, budget=budget, depth=depth + 1)


def _inspect_proc_subst(ps: str, state: dict, budget: WorkBudget, depth: int, share_env_ps: bool = False) -> Decision:
    for pp in lex_shell(ps, budget):
        for pc in pp:
            ptoks = [t.text for t in pc.tokens]
            if not ptoks:
                continue
            pbin = ptoks[0].rsplit("/", 1)[-1].lower()
            if pbin in ("echo", "printf"):
                emitted = " ".join(_extract_echo_printf_args(pbin, ptoks))
                if emitted:
                    hit = analyze_shell(emitted, state=state, budget=budget, depth=depth + 1, share_env=share_env_ps)
                    if hit:
                        return hit
            elif pbin == "cat":
                for _, hbody, _ in pc.heredocs:
                    hit = analyze_shell(hbody, state=state, budget=budget, depth=depth + 1, share_env=share_env_ps)
                    if hit:
                        return hit
                for cf in ptoks[1:]:
                    if not cf.startswith("-"):
                        c_txt, c_ex, c_tl = read_ref_content(cf, state["cwd"], state["env"], state["vfiles"], deadline=budget.deadline)
                        hit = _inspect_script_content(c_txt, c_ex, c_tl, cf, state, budget, depth, share_env=share_env_ps)
                        if hit:
                            return hit
    return analyze_shell(ps, state=state, budget=budget, depth=depth + 1, share_env=share_env_ps)


def _check_script_arg(raw_arg: str, share_env_s: bool, action_label: str, state: dict, budget: WorkBudget, depth: int) -> Decision:
    if raw_arg.startswith("<(") and raw_arg.endswith(")"):
        return _inspect_proc_subst(raw_arg[2:-1], state, budget, depth, share_env_ps=share_env_s)
    script_arg = expand_vars_in_str(raw_arg, state["env"], cwd=state["cwd"])
    resolved = resolve_path(script_arg, state["cwd"], state["env"])
    if TEARDOWN_SCRIPT_PATH_RE.search(resolved) or TEARDOWN_SCRIPT_PATH_RE.search(script_arg):
        return ("force_ask", f"agent-substrate-kit warning: {action_label} Agent Substrate teardown script `{script_arg}`. Confirm before proceeding.")
    c_txt, c_ex, c_tl = read_ref_content(script_arg, state["cwd"], state["env"], state["vfiles"], deadline=budget.deadline)
    return _inspect_script_content(c_txt, c_ex, c_tl, script_arg, state, budget, depth, share_env=share_env_s)


def _eval_shell_binary(
    lead_bin: str,
    toks: List[str],
    cmd: SimpleCommand,
    upstream_heredocs: List[Tuple[str, bool]],
    upstream_prev_echo_args: List[str],
    upstream_last_cat: List[str],
    state: dict,
    budget: WorkBudget,
    depth: int,
    run_inner,
) -> Decision:
    for ps in cmd.proc_substs:
        hit = _inspect_proc_subst(ps, state, budget, depth, share_env_ps=False)
        if hit:
            return hit
    for target in [t for op, t in cmd.redirs if op == "<" and t] + list(upstream_last_cat):
        c_txt, c_ex, c_tl = read_ref_content(target, state["cwd"], state["env"], state["vfiles"], deadline=budget.deadline)
        hit = _inspect_script_content(c_txt, c_ex, c_tl, target, state, budget, depth)
        if hit:
            return hit
    stdin_bodies = (
        [expand_vars_in_str(hs, state["env"], cwd=state["cwd"]) for hs in cmd.here_strings]
        + [b for _, b, _ in cmd.heredocs]
        + [b for b, _ in upstream_heredocs]
        + list(upstream_prev_echo_args)
    )
    for body in stdin_bodies:
        hit = run_inner(body)
        if hit:
            return hit

    j = 1
    while j < len(toks):
        f = toks[j]
        if f == "--":
            j += 1
            break
        if f in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file") and j + 1 < len(toks):
            j += 2
            continue
        if f.startswith("--"):
            j += 1
            continue
        if f.startswith("-") and len(f) > 1:
            if "c" in f[1:]:
                j += 1
                while j < len(toks):
                    nf = toks[j]
                    if nf == "--":
                        j += 1
                        break
                    if nf in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file") and j + 1 < len(toks):
                        j += 2
                        continue
                    if nf.startswith("-") and len(nf) > 1:
                        j += 1
                        continue
                    break
                if j < len(toks):
                    code_str = expand_vars_in_str(toks[j], state["env"], cwd=state["cwd"]) if toks[j].startswith("$") else toks[j]
                    return run_inner(code_str, extra_pos_args=toks[j + 1:])
                return None
            j += 2 if (f[1:].endswith(("o", "O")) and j + 1 < len(toks)) else 1
            continue
        break
    return _check_script_arg(toks[j], False, f"Running via `{lead_bin}`", state, budget, depth) if j < len(toks) else None


def _evaluate_shell_or_script(
    lead_bin: str,
    toks: List[str],
    cmd: SimpleCommand,
    upstream_text: str,
    upstream_heredocs: List[Tuple[str, bool]],
    upstream_prev_echo_args: List[str],
    upstream_last_cat: List[str],
    state: dict,
    budget: WorkBudget,
    depth: int,
    is_xargs: bool = False,
    xargs_repl: Optional[str] = None,
) -> Decision:
    def run_inner(code: str, extra_pos_args: Optional[List[str]] = None) -> Decision:
        if code.strip().startswith("$(") and code.strip().endswith(")"):
            sub_pipes = lex_shell(code.strip()[2:-1], budget)
            if len(sub_pipes) == 1 and len(sub_pipes[0]) == 1 and sub_pipes[0][0].heredocs:
                code = "\n".join(b for _, b, _ in sub_pipes[0][0].heredocs)
        inner_state = state
        if extra_pos_args:
            inner_state = _clone_state(state, pos_args=extra_pos_args[1:])
            for idx_p, val_p in enumerate(extra_pos_args):
                inner_state["env"][str(idx_p)] = val_p
        if is_xargs and upstream_text:
            if xargs_repl and xargs_repl in code:
                if re.search(r"\b(?:delete|scale|replace|drain|revert|patch|rollout)\b", code, re.IGNORECASE):
                    return ("force_ask", "agent-substrate-kit warning: Deleting or mutating Kubernetes resources via 'xargs -I' shell execution; confirm no Agent Substrate resources are targeted.")
                code = code.replace(xargs_repl, "__XARGS_TARGET__")
            elif re.search(r"\b(?:delete|scale|replace|drain|revert|patch|rollout)\b", code, re.IGNORECASE) and "$" in code:
                return ("force_ask", "agent-substrate-kit warning: Dynamic shell delete/mutation fed by xargs; confirm no Agent Substrate resources are targeted.")
        return analyze_shell(code, state=inner_state, budget=budget, depth=depth + 1)

    if lead_bin in SHELL_BINARIES:
        return _eval_shell_binary(lead_bin, toks, cmd, upstream_heredocs, upstream_prev_echo_args, upstream_last_cat, state, budget, depth, run_inner)
    if lead_bin in ("source", "."):
        for ps in cmd.proc_substs:
            hit = _inspect_proc_subst(ps, state, budget, depth, share_env_ps=True)
            if hit:
                return hit
        return _check_script_arg(toks[1], True, "Sourcing", state, budget, depth) if len(toks) >= 2 else None
    if lead_bin == "watch":
        j = _skip_flags(toks, 1, {"-n", "--interval", "-d", "--differences"})
        return run_inner(" ".join(toks[j:])) if j < len(toks) else None
    if lead_bin in ("su", "script"):
        for j, f in enumerate(toks[1:], start=1):
            if f in ("-c", "--command") and j + 1 < len(toks):
                return run_inner(toks[j + 1])
            if f.startswith("--command="):
                return run_inner(f.split("=", 1)[1])
            if lead_bin == "script" and f.startswith("-") and not f.startswith("--") and "c" in f[1:] and j + 1 < len(toks):
                return run_inner(toks[j + 1])
        return None
    if lead_bin == "flock":
        j = 1
        flock_val_flags = {"-w", "--timeout", "--wait", "-E", "--conflict-exit-code"}
        while j < len(toks):
            f = toks[j]
            if f == "--":
                j += 1
                break
            if f in ("-c", "--command") and j + 1 < len(toks):
                return run_inner(toks[j + 1])
            if f.startswith("--command="):
                return run_inner(f.split("=", 1)[1])
            if f.startswith("-"):
                j += 2 if ("=" not in f and f in flock_val_flags and j + 1 < len(toks)) else 1
                continue
            j += 1
            if j < len(toks):
                if toks[j] in ("-c", "--command") and j + 1 < len(toks):
                    return run_inner(toks[j + 1])
                if toks[j].startswith("--command="):
                    return run_inner(toks[j].split("=", 1)[1])
                return _dispatch_inner_tokens(toks[j:], cmd, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, depth)
            break
        return None
    if lead_bin == "tmux":
        j = _skip_flags(toks, 1, {"-L", "-S", "-f", "-T"})
        if j < len(toks) and toks[j].lower() in ("new", "new-session", "neww", "new-window", "splitw", "split-window", "respawn-pane", "respawnp", "send-keys", "send"):
            j = _skip_flags(toks, j + 1, {"-s", "-n", "-t", "-c", "-x", "-y", "-F", "-e", "-l", "-p"})
            return run_inner(" ".join(toks[j:])) if j < len(toks) else None
        return None
    if lead_bin == "parallel" and ":::" in toks:
        idx = toks.index(":::")
        for a in toks[idx + 1:]:
            hit = run_inner(a)
            if hit:
                return hit
        tmpl = " ".join(t for t in toks[1:idx] if not t.startswith("-"))
        return run_inner(tmpl + " " + " ".join(toks[idx + 1:])) if tmpl else None
    if lead_bin == "eval" and len(toks) >= 2:
        return run_inner(" ".join(expand_vars_in_str(t, state["env"], cwd=state["cwd"]) for t in toks[1:]))
    if lead_bin == "ssh":
        for _, body, _ in cmd.heredocs:
            hit = run_inner(body)
            if hit:
                return hit
        j = _skip_flags(toks, 1, {"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w"})
        if j + 1 < len(toks):
            rem = toks[j + 2:] if (toks[j + 1] == "--") else toks[j + 1:]
            if rem:
                return _dispatch_inner_tokens(rem, cmd, upstream_text, upstream_heredocs, upstream_last_cat, state, budget, depth)
    return None


# --- Shell State & Pipeline Analysis ---

def _assign_array(m_arr, state: dict):
    elems = [x.strip("'\"") for x in m_arr.group(3).split() if x.strip()]
    if m_arr.group(2) == "+":
        state["arrays"].setdefault(m_arr.group(1), []).extend(elems)
    else:
        state["arrays"][m_arr.group(1)] = elems


def _resolve_assign_val(raw_val: str, state: dict, budget: WorkBudget) -> str:
    stripped_v = raw_val.strip()
    if stripped_v.startswith("$(") and stripped_v.endswith(")") and "<<" in stripped_v:
        sub_p = lex_shell(stripped_v[2:-1], budget)
        if len(sub_p) == 1 and len(sub_p[0]) == 1 and sub_p[0][0].heredocs:
            return "\n".join(b for _, b, _ in sub_p[0][0].heredocs)
    return expand_vars_in_str(raw_val, state["env"], cwd=state["cwd"])


def _parse_leading_assignments(toks_obj: List[Token], upstream_text: str, state: dict, budget: WorkBudget) -> int:
    k = 0
    while k < len(toks_obj):
        w, raw_w = toks_obj[k].text, toks_obj[k].raw
        if w in SHELL_KEYWORDS:
            k += 1
            continue
        if w == "alias" and k + 1 < len(toks_obj):
            for t_al in toks_obj[k + 1:]:
                if not t_al.text.startswith("-"):
                    m_al = ENV_ASSIGN_TEXT_RE.match(t_al.text)
                    if m_al:
                        state["aliases"][m_al.group(1)] = m_al.group(2)
            return len(toks_obj)
        if w == "for" and k + 1 < len(toks_obj):
            in_src = " ".join(t.text for t in toks_obj[k + 3:]) if (k + 2 < len(toks_obj) and toks_obj[k + 2].text == "in") else ""
            state["loops"][toks_obj[k + 1].text] = in_src
            return len(toks_obj)
        if w == "while":
            nxt = [t.text for t in toks_obj[k + 1:k + 4]]
            if "read" in nxt and not any(t in ("kubectl", "gcloud", "ate-setup", "!") for t in nxt):
                r_idx = nxt.index("read") + k + 1
                for rv in [t.text for t in toks_obj[r_idx + 1:] if not t.text.startswith("-")]:
                    state["loops"][rv] = upstream_text
                return len(toks_obj)
            k += 1
            continue
        if w in ("export", "declare", "typeset", "local", "readonly"):
            for t_ass in toks_obj[k + 1:]:
                if t_ass.text.startswith("-"):
                    continue
                m_arr = ARRAY_ASSIGN_RE.match(t_ass.raw)
                if m_arr:
                    _assign_array(m_arr, state)
                elif ENV_ASSIGN_RAW_RE.match(t_ass.raw):
                    m_a = ENV_ASSIGN_TEXT_RE.match(t_ass.text)
                    if m_a:
                        state["env"][m_a.group(1)] = _resolve_assign_val(m_a.group(2), state, budget)
            return len(toks_obj)
        m_arr = ARRAY_ASSIGN_RE.match(raw_w)
        if m_arr:
            _assign_array(m_arr, state)
            k += 1
            continue
        if ENV_ASSIGN_RAW_RE.match(raw_w):
            m_env = ENV_ASSIGN_TEXT_RE.match(w)
            if m_env:
                state["env"][m_env.group(1)] = _resolve_assign_val(m_env.group(2), state, budget)
                k += 1
                continue
        break
    return k


def _expand_cmd_tokens(toks_obj: List[Token], k: int, state: dict, budget: WorkBudget, depth: int) -> Tuple[List[str], Decision]:
    toks: List[str] = []
    for t_obj in toks_obj[k:]:
        tw = t_obj.text
        if state.get("pos_args") and tw in ("$@", "${@}", "$*", "${*}"):
            toks.extend(state["pos_args"])
            continue
        m_aexp = re.match(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\[[@*]\]\}$", tw)
        if m_aexp and m_aexp.group(1) in state["arrays"]:
            toks.extend(state["arrays"][m_aexp.group(1)])
            continue
        if not t_obj.quoted and ("$" in tw or "`" in tw):
            exp_tw = expand_vars_in_str(tw, state["env"], cwd=state["cwd"])
            if exp_tw != tw and any(c in exp_tw for c in (" ", "\t")):
                toks.extend(exp_tw.split())
                continue
            toks.append(exp_tw)
            continue
        toks.append(tw)

    if toks and toks[0] in state.get("aliases", {}):
        al_parts = state["aliases"][toks[0]].split()
        if al_parts:
            toks = al_parts + toks[1:]

    if toks and toks[0] in state["funcs"]:
        fbody, fargs = state["funcs"][toks[0]], toks[1:]
        joined_fargs = " ".join(fargs)
        inlined = fbody
        for pat in ('"$@"', '"${@}"', "$@", "${@}", '"$*"', '"${*}"', "$*"):
            inlined = inlined.replace(pat, joined_fargs)
        for a_idx, a_val in enumerate(fargs, start=1):
            inlined = inlined.replace(f"${a_idx}", a_val).replace(f"${{{a_idx}}}", a_val)
        return [], analyze_shell(inlined, state=state, budget=budget, depth=depth + 1)

    if toks:
        exp0 = expand_vars_in_str(toks[0], state["env"], cwd=state["cwd"])
        if exp0 != toks[0]:
            if " " in exp0.strip():
                suffix = (" " + " ".join(toks[1:])) if len(toks) > 1 else ""
                return [], analyze_shell(exp0 + suffix, state=state, budget=budget, depth=depth + 1)
            toks[0] = exp0
        else:
            base0 = _bin_base(toks[0])
            if base0 not in TARGET_BINARIES and base0 not in SHELL_BINARIES and base0.startswith("$") and len(toks) >= 2:
                nxt = toks[1].lower()
                if nxt in ("delete", "ate", "scale", "patch", "drain", "replace", "rollout"):
                    toks[0] = "kubectl"
                elif nxt in ("container", "storage", "compute", "alpha", "beta"):
                    toks[0] = "gcloud"
    return toks, None


def _record_writes(lead_bin: str, toks: List[str], cmd: SimpleCommand, state: dict):
    if lead_bin in ("cd", "pushd") and len(toks) >= 2 and not toks[1].startswith("-"):
        state["cwd"] = resolve_path(toks[1], state["cwd"], state["env"])
    for op, target in cmd.redirs:
        if op in (">", ">>") and target and target != "/dev/null":
            state["written_paths"].add(resolve_path(target, state["cwd"], state["env"]))
    if lead_bin in ("cp", "mv"):
        non_flags = [a for a in toks[1:] if not a.startswith("-")]
        if len(non_flags) >= 2:
            state["written_paths"].add(resolve_path(non_flags[-1], state["cwd"], state["env"]))
    if cmd.heredocs:
        joined_hd = "\n".join(b for _, b, _ in cmd.heredocs)
        for op, target in cmd.redirs:
            if op in (">", ">>") and target and target != "/dev/null":
                state["vfiles"][resolve_path(target, state["cwd"], state["env"])] = joined_hd
        if lead_bin == "tee":
            for a in toks[1:]:
                if not a.startswith("-") and a != "/dev/null":
                    state["vfiles"][resolve_path(a, state["cwd"], state["env"])] = joined_hd
    elif lead_bin in ("echo", "printf") and cmd.redirs:
        written = " ".join(_extract_echo_printf_args(lead_bin, toks))
        for op, target in cmd.redirs:
            if op in (">", ">>") and target and target != "/dev/null":
                rp = resolve_path(target, state["cwd"], state["env"])
                state["vfiles"][rp] = (state["vfiles"][rp] + "\n" + written) if (op == ">>" and rp in state["vfiles"]) else written


def _eval_env_prefix(toks: List[str], state: dict, budget: WorkBudget, depth: int) -> Decision:
    j = 1
    while j < len(toks):
        f = toks[j]
        if f == "-S" and j + 1 < len(toks):
            return analyze_shell(toks[j + 1], state=state, budget=budget, depth=depth + 1)
        m_e = ENV_ASSIGN_TEXT_RE.match(f)
        if m_e:
            state["env"][m_e.group(1)] = expand_vars_in_str(m_e.group(2), state["env"], cwd=state["cwd"])
            j += 1
        elif f in ("-u", "-C", "--chdir", "--unset") and j + 1 < len(toks):
            if f in ("-C", "--chdir"):
                state["cwd"] = resolve_path(toks[j + 1], state["cwd"], state["env"])
            j += 2
        elif f.startswith("-"):
            j += 1
        else:
            break
    return None


def _eval_make_teardown(toks: List[str], state: dict, budget: WorkBudget) -> Decision:
    make_dir, make_file = state["cwd"], "Makefile"
    for j_m, t_m in enumerate(toks[1:], start=1):
        if t_m in ("-C", "--directory") and j_m + 1 < len(toks):
            make_dir = resolve_path(toks[j_m + 1], state["cwd"], state["env"])
        elif t_m in ("-f", "--file") and j_m + 1 < len(toks):
            make_file = toks[j_m + 1]
    args_hint = bool(MAKE_TEARDOWN_HINT_RE.search(" ".join(toks[1:])))
    mk_content, mk_exists, _ = read_ref_content(make_file, make_dir, state["env"], state["vfiles"], deadline=budget.deadline)
    mk_hint = bool(mk_exists and mk_content and re.search(r"\b(?:ate-setup|cleanup-gcp|ate-system|agent-substrate|substrate-gke)\b", mk_content, re.IGNORECASE))
    cwd_hint = (not mk_exists) and bool(MAKE_TEARDOWN_HINT_RE.search(make_dir))
    if args_hint or mk_hint or cwd_hint:
        return ("force_ask", "agent-substrate-kit warning: 'make teardown' deletes the Agent Substrate cluster, PostgreSQL disk, and buckets. Confirm before proceeding.")
    return None


def _eval_go_run(toks: List[str], cmd: SimpleCommand, upstream_text: str, upstream_heredocs, prev_cat_files, state: dict, budget: WorkBudget, depth: int) -> Decision:
    run_idx = toks.index("run", 1)
    go_cwd = state["cwd"]
    for gi in range(1, run_idx):
        if toks[gi] == "-C" and gi + 1 < run_idx:
            go_cwd = resolve_path(toks[gi + 1], state["cwd"], state["env"])
    for idx in range(run_idx + 1, len(toks)):
        pkg = toks[idx]
        resolved_pkg = resolve_path(pkg, go_cwd, state["env"]) if pkg.startswith(".") else pkg
        for suffix, binary in (("cmd/kubectl-ate", "kubectl-ate"), ("cmd/ate-setup", "ate-setup")):
            if suffix in pkg or resolved_pkg.endswith(suffix):
                return evaluate_target_command([binary] + toks[idx + 1:], cmd, upstream_text, upstream_heredocs, prev_cat_files, state, budget, _CALLBACKS, depth=depth)
    return None


def _extract_xargs_info(toks: List[str]) -> Tuple[bool, Optional[str]]:
    xargs_val_flags = {"-a", "--arg-file", "-n", "-L", "-P", "-d", "-s", "-E", "--max-args", "--max-procs", "--delimiter"}
    for xi, xt in enumerate(toks):
        if xt.rsplit("/", 1)[-1].lower() == "xargs":
            xargs_repl: Optional[str] = None
            xj = xi + 1
            while xj < len(toks) and toks[xj].startswith("-"):
                xf = toks[xj]
                if xf in ("-I", "-i") and xj + 1 < len(toks):
                    xargs_repl = toks[xj + 1]
                    xj += 2
                elif xf.startswith("-I") and len(xf) > 2:
                    xargs_repl = xf[2:]
                    xj += 1
                elif xf.startswith("--replace="):
                    xargs_repl = xf.split("=", 1)[1]
                    xj += 1
                elif xf in xargs_val_flags and xj + 1 < len(toks):
                    xj += 2
                else:
                    xj += 1
            return True, xargs_repl
    return False, None


def analyze_shell(
    src: str,
    state: Optional[dict] = None,
    budget: Optional[WorkBudget] = None,
    depth: int = 0,
    share_env: bool = False,
) -> Decision:
    if not src.strip():
        return None
    if depth > 6:
        if RISKY_LARGE_CMD_RE.search(src):
            return ("force_ask", "agent-substrate-kit notice: Command nesting depth exceeds static analysis limit; review manually before running.")
        return None
    if budget is None:
        budget = WorkBudget()
    state = _new_state() if state is None else (state if share_env else _clone_state(state))

    src = extract_local_functions(src, state["funcs"], _FUNC_SKIP_NAMES)
    pipelines = lex_shell(src, budget)
    cwd_stack: List[str] = []

    for pipe in pipelines:
        if len(pipe) == 1 and pipe[0].marker == "SUBSHELL_OPEN":
            cwd_stack.append(state["cwd"])
            continue
        if len(pipe) == 1 and pipe[0].marker == "SUBSHELL_CLOSE":
            if cwd_stack:
                state["cwd"] = cwd_stack.pop()
            continue

        upstream_buf: List[str] = []
        upstream_len = 0
        upstream_heredocs: List[Tuple[str, bool]] = []
        prev_echo_args: List[str] = []
        prev_cat_files: List[str] = []

        for cmd in pipe:
            budget.tick()
            upstream_text = " ".join(upstream_buf)
            k = _parse_leading_assignments(cmd.tokens, upstream_text, state, budget)

            env_sig = tuple(sorted(state["env"].items()))
            for prefix, items in (("", cmd.substs), ("PS:", cmd.proc_substs)):
                for sub in items:
                    mkey = (prefix + sub, env_sig, state["cwd"])
                    if mkey not in budget.seen_substs:
                        budget.seen_substs.add(mkey)
                        hit = analyze_shell(sub, state=state, budget=budget, depth=depth + 1)
                        if hit:
                            return hit

            toks, early_hit = _expand_cmd_tokens(cmd.tokens, k, state, budget, depth)
            if early_hit:
                return early_hit

            lead_bin = _bin_base(toks[0]) if toks else ""
            _record_writes(lead_bin, toks, cmd, state)

            if toks:
                if lead_bin in WRAPPER_CMDS:
                    hit = _evaluate_shell_or_script(lead_bin, toks, cmd, upstream_text, upstream_heredocs, prev_echo_args, prev_cat_files, state, budget, depth)
                    if hit:
                        return hit
                elif lead_bin == "find":
                    for idx, t in enumerate(toks):
                        if t in ("-exec", "-execdir") and idx + 1 < len(toks):
                            end = idx + 1
                            while end < len(toks) and toks[end] not in (";", "+"):
                                end += 1
                            if toks[idx + 1:end]:
                                hit = _dispatch_inner_tokens(toks[idx + 1:end], cmd, upstream_text, upstream_heredocs, prev_cat_files, state, budget, depth)
                                if hit:
                                    return hit
                elif lead_bin not in INERT_COMMANDS:
                    if lead_bin == "env":
                        hit = _eval_env_prefix(toks, state, budget, depth)
                        if hit:
                            return hit
                    if lead_bin == "make" and any(t == "teardown" for t in toks[1:]):
                        hit = _eval_make_teardown(toks, state, budget)
                        if hit:
                            return hit
                    if lead_bin == "go" and "run" in toks[1:]:
                        hit = _eval_go_run(toks, cmd, upstream_text, upstream_heredocs, prev_cat_files, state, budget, depth)
                        if hit:
                            return hit

                    is_xargs, xargs_repl = _extract_xargs_info(toks)
                    matched_inner = False
                    is_exec_wrap = lead_bin in EXEC_WRAPPERS
                    for idx, tok in enumerate(toks):
                        base = _bin_base(tok)
                        if base in SCRIPT_TARGETS and idx > 0 and not is_exec_wrap:
                            continue
                        if base in TARGET_BINARIES or base in SCRIPT_TARGETS:
                            hit = evaluate_target_command(toks[idx:], cmd, upstream_text, upstream_heredocs, prev_cat_files, state, budget, _CALLBACKS, is_xargs=is_xargs, depth=depth)
                            if hit:
                                return hit
                            matched_inner = True
                            break
                        if idx > 0 and base in (WRAPPER_CMDS - {"."}):
                            hit = _evaluate_shell_or_script(base, toks[idx:], cmd, upstream_text, upstream_heredocs, prev_echo_args, prev_cat_files, state, budget, depth, is_xargs=is_xargs, xargs_repl=xargs_repl)
                            if hit:
                                return hit
                            matched_inner = True
                            break
                        if idx > 0 and is_exec_wrap and ("/" in tok or tok.endswith(".sh")) and base not in EXEC_WRAPPERS:
                            script_raw = expand_vars_in_str(tok, state["env"], cwd=state["cwd"])
                            c_txt, c_ex, c_tl = read_ref_content(script_raw, state["cwd"], state["env"], state["vfiles"], deadline=budget.deadline)
                            if c_ex:
                                hit = _inspect_script_content(c_txt, c_ex, c_tl, script_raw, state, budget, depth)
                                if hit:
                                    return hit
                                matched_inner = True
                                break
                    if not matched_inner and ("/" in toks[0] or toks[0].endswith(".sh")):
                        script_raw = expand_vars_in_str(toks[0], state["env"], cwd=state["cwd"])
                        c_txt, c_ex, c_tl = read_ref_content(script_raw, state["cwd"], state["env"], state["vfiles"], deadline=budget.deadline)
                        hit = _inspect_script_content(c_txt, c_ex, c_tl, script_raw, state, budget, depth)
                        if hit:
                            return hit

            if upstream_len < 4096 and toks:
                piece = " ".join(toks[:32])[:512]
                upstream_buf.append(piece)
                upstream_len += len(piece)
            upstream_heredocs = [(b, dq) for _, b, dq in cmd.heredocs] if cmd.heredocs else []
            if lead_bin in ("echo", "printf"):
                p_args = _extract_echo_printf_args(lead_bin, toks)
                prev_echo_args = p_args + ([" ".join(p_args)] if len(p_args) > 1 else [])
            else:
                prev_echo_args = []
            prev_cat_files = [a for a in toks[1:] if not a.startswith("-")] if lead_bin == "cat" else []

    return None


_CALLBACKS = {
    "analyze": analyze_shell,
    "dispatch": _dispatch_inner_tokens,
    "inspect_script": _inspect_script_content,
}


def fast_strip_large_heredocs(src: str) -> Tuple[str, bool]:
    kept: List[str] = []
    pending_delim: Optional[str] = None
    strip_tabs = is_shell_heredoc = is_k8s_del_heredoc = False
    heredoc_re = re.compile(r"(?<!<)<<(-?)\s*(?:['\"]?([A-Za-z_][A-Za-z0-9_-]*)['\"]?)")
    shell_exec_re = re.compile(r"(?:^|[;&|]\s*)(?:sudo\s+|env\s+)?(?:bash|sh|zsh|dash|ksh|ssh)\b", re.IGNORECASE)
    for line in src.replace("\r\n", "\n").splitlines():
        if pending_delim is not None:
            if (line.lstrip("\t") if strip_tabs else line) == pending_delim:
                kept.append(line)
                pending_delim = None
                is_shell_heredoc = is_k8s_del_heredoc = False
            elif is_shell_heredoc and RISKY_LARGE_CMD_RE.search(line):
                return "", True
            elif is_k8s_del_heredoc and body_mentions_substrate_k8s(line):
                return "", True
            continue
        m = heredoc_re.search(line)
        kept.append(line)
        if m:
            pending_delim = m.group(2)
            strip_tabs = (m.group(1) == "-")
            is_shell_heredoc = bool(shell_exec_re.search(line))
            is_k8s_del_heredoc = bool(re.search(r"\bkubectl\b.*\bdelete\b", line, re.IGNORECASE))
    return "\n".join(kept), False


def evaluate_command_str(cmd: str, cwd: str = "") -> Tuple[str, str]:
    if not cmd:
        return ("allow", "")
    first_word = cmd.lstrip().split(None, 1)[0] if cmd.strip() else ""
    if not RELEVANT_KEYWORD_RE.search(cmd) and "/" not in first_word:
        return ("allow", "")

    if len(cmd) > 65536:
        stripped, risky_heredoc = fast_strip_large_heredocs(cmd)
        if risky_heredoc:
            return ("force_ask", "agent-substrate-kit warning: Large heredoc (>64 KB) executed via shell or kubectl delete contains risky/Substrate content; review manually before running.")
        if len(stripped) > 65536:
            if RISKY_LARGE_CMD_RE.search(stripped):
                return ("force_ask", "agent-substrate-kit notice: Command exceeds 64 KB static analysis limit and contains potentially risky keywords; review manually before running.")
            return ("allow", "")
        cmd = stripped
        first_word = cmd.lstrip().split(None, 1)[0] if cmd.strip() else ""
        if not RELEVANT_KEYWORD_RE.search(cmd) and "/" not in first_word:
            return ("allow", "")

    budget = WorkBudget()
    try:
        hit = analyze_shell(cmd, state=_new_state(cwd=cwd), budget=budget)
    except _BudgetExceeded:
        return ("force_ask", "agent-substrate-kit notice: Command complexity exceeds static analysis budget; review this command manually before running.")
    if hit:
        return hit
    if budget.unterminated and RISKY_LARGE_CMD_RE.search(cmd):
        return ("force_ask", "agent-substrate-kit notice: Command contains an unterminated quote or command substitution alongside risky keywords; review manually before running.")
    return ("allow", "")
