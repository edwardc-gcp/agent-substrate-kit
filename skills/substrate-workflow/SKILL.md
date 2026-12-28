---
name: substrate-workflow
description: >-
  Entry-point workflow router for CNCF Agent Substrate (`ate.dev`) using `ate-kit`.
  Use immediately after `ate-kit setup` or whenever a user wants to adopt, deploy,
  scale, benchmark, upgrade, harden, triage, or tear down stateful AI agents on
  Agent Substrate across GKE, EKS, AKS, or Kind. Routes to `substrate-adopt`,
  `substrate-ops`, `substrate-perf`, or `substrate-fleet` and enforces
  deterministic `ate-kit` CLI execution plus human approval gates.
compatibility: Requires `ate-kit`, `kubectl`, and `kubectl-ate`.
---

# Agent Substrate Workflow (`substrate-workflow`)

Turn high-level engineering intent into safe, verifiable **CNCF Agent Substrate (`ate.dev`, `v1.1.x`)** operations using the **`ate-kit`** CLI.

## 1. Resolving `ate-kit` & Core Operating Principles

- **How to invoke `ate-kit`:** If `ate-kit` is on `PATH`, call `ate-kit <subcommand>`. When installed via `agy plugin install` (without `uv`/`pip`), run the bundled zero-dependency launcher two directories above this `SKILL.md`: `"<plugin-dir>/scripts/ate-kit" <subcommand>`.

1. **Prefer `ate-kit` over ad-hoc multi-step bash:** Use `ate-kit preflight`, `validate`, `upgrade`, `egress`, `access`, `triage`, `sizing`, `benchmark`, `jwt`, `fleet`, `upgrade-plan`, and `teardown` so state-machine ordering, optimistic concurrency (`metadata.uid`/`version`), capacity math, and empty-policy edge cases are handled deterministically.
2. **Respect the two control planes:** Kubernetes CRDs (`WorkerPool`, `SandboxConfig` in `ate.dev/v1`) are managed with `kubectl`; tenant runtime records (`Atespace`, `ActorTemplate`, `Actor`, `Tag`, `Worker`, `EgressPolicy`, `AccessPolicy`) live in PostgreSQL and are managed with `kubectl ate` / `ate-kit`. Never confuse Agent Substrate with GKE Agent Sandbox (`SandboxTemplate`/`SandboxClaim`).
3. **Require explicit user approval before destructive actions:**
   - Before running `kubectl delete pod` on a Worker Pod hosting active Actors (triggers `ACTOR_STATE_CRASHED`), ask the user to confirm.
   - Before running `kubectl ate revert actor` (discards unsaved live RAM), confirm the Actor is `CRASHED` or ask the user.
   - Before running `ate-kit teardown --yes` or deleting `ate-system` / a GKE cluster, preview with `--dry-run` first and wait for confirmation. Never delete a cluster before `ate-system` and its 500 GiB `data-postgres-0` PV are removed.
4. **Always finish with an objective verification gate:** Confirm live behavior (`curl /state`, `curl /probe`, `kubectl ate get actors`, `ate-kit preflight`, or zero orphaned disks) rather than stopping after a command returns exit 0.

---

## 2. Route the User's Request

Read the matching sibling skill (`SKILL.md` in the same skills root) before taking action:

| User Intent | Read Skill | Primary `ate-kit` Commands |
| :--- | :--- | :--- |
| Check cluster readiness, onboard/refactor an agent (`Zero-Secrets`, `durableDir`, `SIGTERM handle_exit`, `idle_gateway`), author/validate `ate.dev/v1` manifests | **`substrate-adopt`** | `ate-kit preflight`, `ate-kit validate` |
| Upgrade `v1 -> v2` without losing `/workspace`, clone Tags, recover `ACTOR_STATE_CRASHED`, enforce OpenFGA `AccessPolicy` (`--token-file`), update `EgressPolicy` live, cross-pod trace/triage, safe cluster teardown | **`substrate-ops`** | `ate-kit upgrade`, `ate-kit access bind`, `ate-kit egress allow`, `ate-kit triage`, `ate-kit teardown` |
| Right-size WorkerPools & Actor limits (`slots_per_worker`), benchmark P50/P95/P99 & `503` bursts, build in-cluster `ate-target-actor` mTLS gateways, tune `ASYNCHRONOUS` local-disk cache, configure GKE `ComputeClass` / Standby `CapacityBuffer`, or deploy Managed Prometheus SLOs | **`substrate-perf`** | `ate-kit sizing`, `ate-kit benchmark` |
| Deploy Cloud Hypervisor `microvm` WorkerPools (GKE nested virtualization), multi-container guest cgroup OOM isolation, parallel coding-agent fleets, Per-Actor `actorJwt` / Google Cloud WIF `tokenExchange`, zero-downtime JWT key rotation, or 4-phase control-plane rolling upgrades | **`substrate-fleet`** | `ate-kit egress allow-jwt`, `ate-kit egress allow-wif`, `ate-kit jwt`, `ate-kit fleet`, `ate-kit upgrade-plan` |

---

## 3. Quick Command Cheatsheet

```bash
# 1. Verify Kubernetes >=1.37, CRDs, uniform x86 nodes, and ate-system
ate-kit preflight

# 2. Validate manifests (and v1/v2 volume parity before upgrades)
ate-kit validate manifests/actor-template-v2.yaml --compare-volumes manifests/actor-template-v1.yaml

# 3. Capacity-safe v1 -> v2 upgrade (suspends first, tags rollback, waits for Golden Snapshot, resumes with --trace)
ate-kit upgrade dev-alice -a triage-lab --to-template triage-bot-v2 --template-file v2.yaml --tag pre-v2-upgrade

# 4. Least-privilege OpenFGA AccessPolicy + scoped token (--audience api.ate-system.svc)
ate-kit access bind -a triage-lab --sa triage-lab:triage-viewer --role viewer --create-sa --token-out /tmp/viewer.token

# 5. Live EgressPolicy update without restarting Actor (handles exit-0 empty trap + 15s TTL wait)
ate-kit egress allow dev-alice -a triage-lab --host api.github.com --port 443 --wait

# 6. Cross-plane incident RCA (Substrate + K8s + EgressPolicy + Worker capacity + Cloud Logging filter)
ate-kit triage dev-carol -a triage-lab --worker-ns triage-lab

# 7. Deterministic fleet sizing & 3-way FinOps cost calculation
ate-kit sizing --actors 50 --active-fraction 0.10 --burst 2.5 --actor-cpu 500m --actor-mem 512Mi --worker-cpu 3 --worker-mem 10Gi

# 8. Multi-Actor concurrency wave benchmark with Before/After comparison
ate-kit benchmark --base-url http://127.0.0.1:8080 --actor-prefix eng- --actor-count 24 --waves 3 --concurrency 12 --save-json /tmp/bench-baseline.json

# 9. Per-Actor OIDC JWT / Google Cloud WIF egress, key rotation, fleet dispatch & upgrade audit
ate-kit egress allow-jwt coder-inc-201 -a coding-fleet --host pr-gate.coding-fleet.svc.cluster.local --port 8080 --http --audience https://pr-gate.coding-fleet.svc --wait
ate-kit egress allow-wif coder-inc-201 -a coding-fleet --host storage.googleapis.com --project-number "$PROJECT_NUMBER" --pool ate-pool --provider ate-idp --wait
ate-kit jwt list && ate-kit jwt jwks --out /tmp/ate-jwks.json
ate-kit fleet dispatch --base-url http://127.0.0.1:8080 --tasks tasks.json --concurrency 3
ate-kit upgrade-plan --target-version v1.2.0

# 10. Safe ordered teardown (preview first; waits for data-postgres-0 PV before cluster delete)
ate-kit teardown -a triage-lab --full-cluster --cluster substrate-lab --location us-central1-a --project "$PROJECT_ID" --dry-run
```

---

## 4. Reference Sheets

Consult these bundled references when deeper specifics are needed:
- [agent_contracts.md](../../references/agent_contracts.md) — 6 runtime invariants (including `uvicorn >= 0.29 / 0.55` `handle_exit` for `SIGTERM`).
- [cli_and_state_cheatsheet.md](../../references/cli_and_state_cheatsheet.md) — `v1.1.x` schema rules, state machine, and CLI pitfalls.
- [provider_gke.md](../../references/provider_gke.md) — GKE 1.37+ uniform x86 sizing and Cloud Logging filters.
- [ate_docs_map.md](../../references/ate_docs_map.md) — Raw Markdown URLs on `ate.dev` (also printable via `ate-kit docs`).
