# `agent-substrate-kit` (`ate-kit`)

The CLI and skills that turn any coding agent into an expert at adopting, operating, hardening, and triaging stateful AI agents on **CNCF Agent Substrate (`ate.dev`)** across GKE, EKS, AKS, and Kind.

**Works seamlessly with:** [Antigravity CLI (`agy`)](https://antigravity.google/) • [Claude Code](https://docs.anthropic.com/en/docs/claude-code) • [Codex](https://github.com/openai/codex) • *and standalone in any terminal without a coding agent.*

---

## Why `ate-kit`?

Base coding models have zero built-in knowledge of CNCF Agent Substrate (`kubectl ate`), and standard Kubernetes intuition breaks on Day 2:

- `WorkerPool` / `SandboxConfig` live in Kubernetes `etcd` (`kubectl`), while `Atespace`, `ActorTemplate`, `Actor`, `Tag`, `EgressPolicy`, and `AccessPolicy` live in PostgreSQL (`kubectl ate`).
- `ActorTemplate` is immutable: upgrading `v1 -> v2` requires identical `volumes`/`volumeMounts`, falls back to `SNAPSHOT_FIDELITY_VOLUMES`, and deadlocks single-slot WorkerPools if you create `v2` before suspending the running Actor.
- `uvicorn >= 0.29` (including `0.55.0`) removed `Server.install_signal_handlers()`; PID 1 must override `Server.handle_exit()` to stay alive on `SIGTERM` during the 30-minute eviction window.
- `kubectl ate get egress-policy` exits `0` even when no policy exists, and live updates require preserving `metadata.uid`/`version` plus waiting up to 15s for DNS + egress cache convergence.
- Deleting a GKE cluster before removing `ate-system` and waiting for `data-postgres-0` PV release leaves behind a billable **500 GiB Persistent Disk**.

`ate-kit` encodes these invariants into **one zero-dependency CLI** plus **5 modular skills** (`substrate-workflow`, `substrate-adopt`, `substrate-ops`, `substrate-perf`, `substrate-fleet`) so your coding agent executes Day-2 operations, benchmarking, FinOps right-sizing, MicroVM coding fleets, per-Actor JWT/WIF federation, and control-plane upgrade audits reliably on the first try.

---

## Get Started

**Prerequisites:** Python 3.9+, `kubectl`, `kubectl-ate`, and optionally [`uv`](https://docs.astral.sh/uv/getting-started/installation/).

### Option 1: Native Antigravity CLI (`agy`) plugin install (zero `uv`/`pip` needed)

```bash
agy plugin install https://github.com/edwardc-gcp/agent-substrate-kit/tree/v0.4.0
```

This immediately loads all 5 skills (`substrate-workflow`, `substrate-adopt`, `substrate-ops`, `substrate-perf`, `substrate-fleet`), `rules/AGENTS.md`, and the zero-install `scripts/ate-kit` launcher inside `agy`.

### Option 2: Hand `setup.md` to any coding agent (`agy`, Claude Code, or Codex)

Paste this prompt into your coding agent:

```text
Follow https://raw.githubusercontent.com/edwardc-gcp/agent-substrate-kit/main/setup.md
```

Your coding agent will explain what setup installs, offer `--dry-run` or `--workspace`, install `ate-kit` on `PATH` plus all 3 skills, and immediately load `substrate-workflow/SKILL.md`.

### Option 3: Install `ate-kit` directly in your terminal

```bash
uv tool install --force git+https://github.com/edwardc-gcp/agent-substrate-kit.git
ate-kit setup
```

<details>
<summary>Alternative: one-shot via uvx or pip</summary>

```bash
# One-shot via uvx
uvx --from git+https://github.com/edwardc-gcp/agent-substrate-kit.git ate-kit setup

# Standard pip
pip install --user git+https://github.com/edwardc-gcp/agent-substrate-kit.git
ate-kit setup
```

</details>

---

## Agent Skills

| Skill | What your coding agent learns |
| :--- | :--- |
| **`substrate-workflow`** | Entry-point router printed by `ate-kit setup`; enforces two-control-plane discipline, `ate-kit` command preference, explicit approval before destructive actions, and objective verification gates |
| **`substrate-adopt`** | Onboarding & refactoring agent code for Agent Substrate: Zero-Secrets Egress, MITM trust bundles, `durableDir`, `uvicorn >= 0.29` `handle_exit` for `SIGTERM`, Golden Snapshot determinism, idle-suspend gateways + 5s Request Parking |
| **`substrate-ops`** | Day-2 operations with `ate-kit`: capacity-safe `v1 -> v2` upgrades, Tag cloning, `ACTOR_STATE_CRASHED` recovery (`revert`), OpenFGA `AccessPolicy` (`--token-file`), live `EgressPolicy` updates, cross-pod `--trace` & Cloud Logging triage, and safe teardown |
| **`substrate-perf`** | Production scaling, benchmarking & FinOps: `slots_per_worker` packing math, in-cluster `ate-target-actor` SPIFFE mTLS gateways, `ASYNCHRONOUS` local-disk caching vs. `SYNCHRONOUS` eviction, GKE custom `ComputeClass` + Standby `CapacityBuffer` (~8% idle cost), and GMP `ClusterRules` SLOs |
| **`substrate-fleet`** | Hybrid `gVisor` + Cloud Hypervisor `MicroVM` coding fleets on GKE nested virtualization, multi-container guest cgroup OOM isolation, Per-Actor OIDC `actorJwt` + Google Cloud WIF (`tokenExchange`), zero-downtime JWT key rotation, and 4-phase control-plane rolling upgrades |

---

## CLI Commands

Every mutating command supports `--dry-run` and structured `--json` output (and works standalone in any terminal without a coding agent):

| Command | What it does |
| :--- | :--- |
| `ate-kit setup [--dry-run] [--workspace]` | Installs the 4 skills into detected coding agents (`agy`, Claude Code, Codex), checks `kubectl`/`kubectl-ate`, and prints `substrate-workflow/SKILL.md` on the last line |
| `ate-kit preflight` | Checks K8s >=1.37, `PodCertificateRequest`/`ClusterTrustBundle`, `ate.dev/v1` CRDs, `ate-system` health, and uniform x86 Worker nodes (GKE, EKS, AKS, Kind) |
| `ate-kit validate <path> [--compare-volumes <v1.yaml>]` | Offline static validator catching `e2-*`, `:latest`, obsolete `readyz`/`v1alpha1`, inline secrets, forbidden mounts, and `v1`/`v2` volume/mount mismatches |
| `ate-kit upgrade <actor> -a <ns> --to-template <v2>` | Capacity-safe atomic upgrade: verifies volume parity, suspends (`--mode=sync`) + creates rollback Tag *before* registering `v2` Golden Snapshot, updates actor, resumes with `--trace` |
| `ate-kit access bind -a <ns> --sa <ns:sa> --role <role>` | Creates SA (optional), binds least-privilege OpenFGA `AccessPolicy`, and mints `--audience api.ate-system.svc` JWT (`--token-out`, `chmod 600`) |
| `ate-kit egress allow <actor> -a <ns> --host <host>` | Safe live `EgressPolicy` read-modify-write preserving `metadata.uid`/`version`, handling empty exit-0 trap, supporting `--replace-header`, `allow-jwt`, `allow-wif` (Google Cloud STS), and `--wait` (15s TTL) |
| `ate-kit jwt list \| jwks \| rotate-plan` | Lists `actor-id-jwt-pool` signing keys, exports live OIDC JWKS JSON (`--out`, ready for WIF `--jwk-json-path`), and prints the 6-step zero-downtime key rotation runbook |
| `ate-kit fleet dispatch --base-url <url> --tasks <json>` | Dispatches heterogeneous coding/triage tasks concurrently across a fleet of Actors and prints per-Actor test, OOM-isolation, `sub`/`kid`, and GCS WIF outcomes |
| `ate-kit upgrade-plan [--target-version <v>]` | Audits all 9 Version Skew components, detects active `--preview` gates affecting rollback guarantees, and prints the strict 4-phase rolling upgrade order |
| `ate-kit triage <actor> -a <ns> [--worker-ns <ns>]` | Cross-plane RCA across Substrate Actor, EgressPolicy, Workers, `ate-system`, Worker Pod events, actor logs, and GKE Cloud Logging filter |
| `ate-kit sizing --actors <N> ... [--json]` | Deterministic WorkerPool packing (`slots_per_worker`, 20% headroom), snapshot bandwidth/disk I/O, and 3-way monthly FinOps cost comparison (Dedicated Pods vs. Static Peak vs. Base + Standby `CapacityBuffer`) |
| `ate-kit benchmark --base-url <url> ... [--compare <file>]` | Zero-dependency concurrent multi-Actor wave benchmarker reporting `200`/`503` rates, P50/P95/P99 latency, and Before vs. After comparison tables |
| `ate-kit teardown -a <ns> [--full-cluster] [--yes]` | Ordered teardown requiring `--yes` (or `--dry-run`), refusing GKE cluster delete until `data-postgres-0` PV is released, and checking for orphaned 500 GiB disks |
| `ate-kit docs` | Prints curated raw Markdown `ate.dev` documentation URLs |

---

## Development & Offline Verification

```bash
bash scripts/validate_plugin.sh
bash scripts/tests/run_all.sh
```

Zero external runtime dependencies (pure Python 3.9+ standard library + GNU Bash 3.2 compatible helper scripts).

## License

Apache License 2.0 — see [LICENSE](LICENSE).
