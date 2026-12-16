#!/usr/bin/env python3
"""Best-effort PreToolUse safety speed-bump parser for agent-substrate-kit.

Inspects common shell, kubectl, kubectl-ate, ate-setup, gcloud, gsutil, and kind
commands and emits `force_ask` before destructive or unsupported Agent Substrate
operations (never hard `deny`). Uses a best-effort work budget and a 2.5 s
SIGALRM watchdog to keep hook latency low and avoid blocking on FIFOs or large trees.

Architecture (strict acyclic DAG under scripts/guard/):
  - guard/files.py : safe file/kustomize I/O (S_ISREG checks), var expansion, config inspection
  - guard/lexer.py : POSIX/Bash lexer, work budget, balanced-brace function scanner
  - guard/rules.py : Agent Substrate / Kubernetes / GKE / kind domain rules
  - guard/shell.py : shell state, wrapper expansion, local script inspection, pipeline analyzer
  - ate_guard.py   : CLI entrypoint, hook JSON formatting, and SIGALRM watchdog

Known limitations (not an adversarial sandbox):
  - Commands run inside interpreters/build tools (`python`, `make`, `npm`, etc.)
    beyond explicit `make teardown` and `go run ./cmd/{kubectl-ate,ate-setup}`.
  - Deliberate shell obfuscation (`base64 | sh`, `k''ubectl`, `kube\\ctl`, mixed case).
  - Unresolvable scripts (compiled binaries, runtime-downloaded/generated scripts,
    or scripts exceeding static inspection limits).
  - Input sent to an already-running shell (`manage_task send_input`, interactive REPLs).

Uses Python 3 standard library only (compatible with Python 3.8+).
"""

import json
import os
import signal
import sys
from typing import Tuple

# Prevent __pycache__ creation inside the plugin directory on direct CLI or test imports.
sys.dont_write_bytecode = True

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from guard.shell import _BudgetExceeded, evaluate_command_str  # noqa: E402


def extract_payload(raw_json: str) -> Tuple[str, str, str]:
    try:
        d = json.loads(raw_json)
    except (ValueError, TypeError):
        return "", "", "invalid"
    if not isinstance(d, dict):
        return "", "", "invalid"

    fmt = "antigravity"
    if "tool_input" in d:
        fmt = "codex" if (os.environ.get("PLUGIN_ROOT") or "turn_id" in d) else "claude"

    cmd = cwd = ""
    tc = d.get("toolCall")
    if isinstance(tc, dict) and isinstance(tc.get("args"), dict):
        args = tc["args"]
        for key in ("CommandLine", "commandLine", "commandline"):
            if isinstance(args.get(key), str):
                cmd = args[key]
                break
        for ckey in ("Cwd", "cwd"):
            if isinstance(args.get(ckey), str) and args[ckey]:
                cwd = args[ckey]
                break
    if not cmd and isinstance(d.get("tool_input"), dict) and isinstance(d["tool_input"].get("command"), str):
        cmd = d["tool_input"]["command"]
    if not cwd:
        if isinstance(d.get("cwd"), str) and d["cwd"]:
            cwd = d["cwd"]
        elif isinstance(d.get("workspacePaths"), list) and d["workspacePaths"] and isinstance(d["workspacePaths"][0], str):
            cwd = d["workspacePaths"][0]

    return cmd, cwd, fmt


def format_hook_json(decision: str, reason: str, fmt: str) -> str:
    if decision == "allow":
        return json.dumps({"decision": "allow"}) if fmt == "antigravity" else ""
    if fmt == "antigravity":
        return json.dumps({"decision": decision, "reason": reason})
    permission = "deny"
    if decision in ("force_ask", "ask"):
        if fmt == "codex":
            reason += " Codex hooks cannot prompt for approval, so this command is blocked; run it manually if you approve."
        else:
            permission = "ask"
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": permission,
            "permissionDecisionReason": reason,
        }
    })


def _watchdog_handler(signum, frame):
    raise _BudgetExceeded()


def main():
    if hasattr(signal, "SIGALRM") and hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, _watchdog_handler)
        signal.setitimer(signal.ITIMER_REAL, 2.5)

    raw = sys.stdin.read()
    args = sys.argv[1:]

    try:
        if "--hook" in args:
            if not raw.strip():
                print(json.dumps({"decision": "allow"}))
                return
            cmd, cwd, fmt = extract_payload(raw)
            if fmt == "invalid":
                print(json.dumps({"decision": "allow"}))
                return
            decision, reason = evaluate_command_str(cmd, cwd=cwd)
            out = format_hook_json(decision, reason, fmt)
            if out:
                print(out)
            elif fmt != "antigravity" and decision == "allow":
                print("ALLOW_CLAUDE_EMPTY")
            return

        if "--extract-json" in args:
            cmd, _, _ = extract_payload(raw)
            sys.stdout.write(cmd)
            return

        cwd = ""
        for i, a in enumerate(args):
            if a == "--cwd" and i + 1 < len(args):
                cwd = args[i + 1]
        decision, reason = evaluate_command_str(raw, cwd=cwd)
        print(decision + "\t" + reason)
    except _BudgetExceeded:
        msg = "agent-substrate-kit notice: Hook analysis exceeded time budget; review this command manually before running."
        print(json.dumps({"decision": "force_ask", "reason": msg}) if "--hook" in args else ("force_ask\t" + msg))
    finally:
        if hasattr(signal, "setitimer"):
            signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == "__main__":
    main()
