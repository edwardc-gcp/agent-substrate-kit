# Agent Substrate Kit (`agent-substrate-kit`)

A lightweight, high-signal [Agent Plugin](https://agent-plugins.org/) for **CNCF Agent Substrate (`ate.dev`, `v1.1.x`, with `v1.0.x` compatibility notes)**, built **Antigravity (`agy`) first** and designed to work across **Kind, GKE, EKS, AKS, and generic Kubernetes clusters**.

Because Agent Substrate `v1.1.x` is new, coding agents without grounding frequently confuse it with GKE Agent Sandbox, emit obsolete `v1alpha1` fields (`readyz`, `snapshotsConfig`), select incompatible Worker node pools (`e2-*`, Autopilot, or GKE Sandbox), place secrets into snapshots, or delete GKE clusters before `ate-system` (orphaning a 500 GiB PostgreSQL Persistent Disk). `agent-substrate-kit` helps catch these failure modes while keeping context overhead minimal.

---

## Installation (Google Antigravity / `agy`)

```bash
agy plugin install https://github.com/edwardc-gcp/agent-substrate-kit.git
```

Or test locally during development by linking this repository into `~/.gemini/config/plugins/agent-substrate-kit`.

> **Multi-agent roadmap:** `v0.1.0` prioritizes Google Antigravity (`agy`). `scripts/ate_guard.sh` already parses both Antigravity (`toolCall.args.CommandLine`) and Claude Code / Codex (`tool_input.command`) payloads; `v0.2.0` will add platform manifests (`.claude-plugin/`, `.agents/plugins/`) and a Claude/Codex `hooks/hooks.json` entry using `${CLAUDE_PLUGIN_ROOT}`.

---

## Design Philosophy: Lite & Robust

- **Zero doc bloat (Pointer + Delta):** Rather than duplicating thousands of lines from `https://ate.dev` that drift every release, `references/ate_docs_map.md` maps tasks directly to `https://ate.dev/llms.txt`, per-page raw Markdown endpoints (`/index.md`), and official GKE docs. Bundled references carry only high-delta gotchas, runtime contracts, and GKE-specific constraints.
- **Minimal always-on footprint:** `rules/AGENTS.md` stays concise (~175 tokens, scoped to Agent Substrate work); full procedures live in two on-demand skills (`0` tokens at rest).
- **Cloud-agnostic core + GKE auto-detection:** Scripts auto-detect the cluster provider from `kubectl` node `providerID` (`gce://`, `kind://`, `aws://`, `azure://`, or bare-metal/generic). No `gcloud` binary is required by any helper script.
- **Best-effort, overridable `PreToolUse` safety speed bump:** `hooks.json` runs `env -u BASH_ENV bash ./scripts/ate_guard.sh` (backed by `scripts/ate_guard.py`, GNU Bash 3.2+ and Python 3.8+ compatible). Small payloads (≤ 8 KB) with unquoted non-Substrate commands exit in pure Bash (~10 ms); larger, quoted, or Substrate-related commands are parsed in a single Python pass with a 64 KB command cap, a 2.5 s watchdog, and a `timeout 4` wrapper when available. The hook uses `force_ask` (never hard `deny`), prompts when common destructive operands (`-f`/`-k`, `-n "$ns"`, loops, `xargs`, `$(...)`, or missing `python3`) cannot be statically resolved, and aims to keep friction low for unrelated Kubernetes/GKE work.

## Known Limitations

The `PreToolUse` hook is a **safety speed bump for well-meaning coding agents**, not an adversarial security sandbox. It does **not** cover:

- **Interpreters and build tools** (`python`, `make`, `npm`, `node`, etc.) — apart from explicit `make teardown` and `go run ./cmd/{kubectl-ate,ate-setup}` heuristics.
- **Deliberate shell obfuscation** (`base64 | sh`, `k''ubectl`, `kube\ctl`, mixed-case binary names on case-insensitive filesystems).
- **Unresolvable scripts** — compiled binaries, scripts downloaded or generated dynamically at runtime, or scripts exceeding the static inspection cap (which prompt or skip depending on context).
- **Input sent to an already-running shell** — e.g., `manage_task send_input`, interactive REPLs, or background daemons outside the `run_command|Bash` tool matcher.

---

## What's Included

| Component | Path | Role |
| :--- | :--- | :--- |
| **Always-on guardrails** | `rules/AGENTS.md` | Short invariants (two control planes and core safety boundaries, scoped to Agent Substrate) |
| **Adoption skill** | `skills/substrate-adopt/SKILL.md` | Cluster preflight, "Substratizing" existing agent code (Zero-Secrets, `durableDir`, `SIGTERM`), `ate.dev/v1` YAML/JSON validation |
| **Day 2 Ops skill** | `skills/substrate-ops/SKILL.md` | Safe `v1 → v2` upgrades with `Tag`, `CRASHED → revert`, `AccessPolicy` RBAC, dynamic `EgressPolicy`, 4-stage rolling upgrades, cross-plane triage, ordered cleanup |
| **`PreToolUse` hook** | `hooks.json` + `scripts/ate_guard.sh` + `scripts/ate_guard.py` | Prompts (`force_ask`) before risky Agent Substrate operations (incompatible GKE Worker pool flags, Substrate cluster/node-pool/VM/bucket deletes, `ate-setup delete` / `cleanup-gcp` / `make teardown`, server-side `--preview` / `ATE_PREVIEW` / `--config`, `kubectl ate` deletes / `revert` / JWT key removal, `ate-system` / `ate-*` namespace / CRD / PVC wipes, `scale --replicas=0`, `patch` replicas to 0, `replace --force`, indirect bulk deletes, Worker Pod/Deployment deletes by label, `ate-*` namespace, or Substrate prefix) |
| **Helper scripts** | `scripts/ate_preflight.sh`, `ate_validate.sh` + `ate_validate.py`, `ate_triage.sh` | Deterministic health tables, structured offline YAML/JSON guardrail checks, and cross-plane (`kubectl` + `kubectl ate` + logs) triage snapshots |
| **Delta references** | `references/*.md` | `ate_docs_map.md`, `cli_and_state_cheatsheet.md`, `agent_contracts.md`, `provider_gke.md` |

---

## Development & Testing

All scripts and hook rules have offline hermetic unit tests using a stubbed `kubectl` / `kubectl-ate` binary:

```bash
bash scripts/validate_plugin.sh
bash scripts/tests/run_all.sh
```
