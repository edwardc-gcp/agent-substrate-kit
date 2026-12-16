---
name: substrate-adopt
description: >-
  Onboards, migrates, and validates stateful AI agents (ADK, LangGraph, Go, Python, coding sandboxes)
  onto CNCF Agent Substrate (v1.1.x / v1.0.x) across Kind, GKE, EKS, AKS, or generic Kubernetes clusters.
  Use when checking cluster readiness, creating WorkerPools/ActorTemplates/EgressPolicies, refactoring
  existing agent code for Agent Substrate contracts (Zero-Secrets Egress, durableDir, SIGTERM), or
  validating ate.dev/v1 manifests. Don't use for Day 2 upgrades, crash recovery, or incident triage
  (use substrate-ops), or for GKE Agent Sandbox (SandboxTemplate/SandboxClaim).
compatibility: Requires bash, python3 (validator), and kubectl (with kubectl-ate plugin). Helper scripts never require gcloud.
---

# Agent Substrate Onboarding & Adoption (`substrate-adopt`)

Equip an existing or greenfield stateful AI agent to run cleanly on **Agent Substrate (`v1.1.x`, with `v1.0.x` notes)**.

## Path Resolution

Helper scripts and reference sheets live at the plugin root (two directories above this `SKILL.md`). Replace `<plugin-dir>` with that absolute path in every command — each shell call starts in a fresh subshell.

---

## Phase 0: Cluster & Environment Preflight (`ate_preflight.sh`)

Before creating resources or installing Agent Substrate, run the cloud-agnostic preflight check:

```bash
bash "<plugin-dir>/scripts/ate_preflight.sh"
```

The script verifies real API-server reachability (`serverVersion`, never `clientVersion`), auto-detects the cluster provider (`gke`, `kind`, `eks`, `aks`, or `generic`/bare-metal), and checks:
- `kubectl` and `kubectl ate --version` availability
- Kubernetes version (`>= 1.37` recommended; `1.36` requires beta `PodCertificateRequest` & `ClusterTrustBundle` enabled; `<= 1.35` is unsupported)
- Both `podcertificaterequests` and `clustertrustbundles` APIs (`kubectl api-resources --api-group=certificates.k8s.io`)
- `ate-system` Pod health and `ate.dev/v1` CRD registration (`workerpools`, `sandboxconfigs`)
- **Worker-eligible** node compatibility (excluding `ate.dev/workloadType=ate-postgres|ate-system-infra` system pools, which are exempt from `e2-*` and GKE Sandbox Worker restrictions per GKE docs)

If creating a new cluster or Worker node pool on **GKE**, read [provider_gke.md](../../references/provider_gke.md) first. For local `kind` or `ate-setup` settings, fetch the exact page listed in [ate_docs_map.md](../../references/ate_docs_map.md).

---

## Phase 1: "Substratize" Agent Code (Runtime Contracts)

When migrating an existing agent (Python ADK, FastAPI, LangGraph, Go, or CLI wrapper) onto Agent Substrate, read [agent_contracts.md](../../references/agent_contracts.md) and audit the codebase against these 6 invariants:

1. **Zero-Secrets Egress:** Sandboxes block `169.254.169.254` and outbound traffic by default (`NXDOMAIN`). Never place API keys or tokens in `ActorTemplate` `env` (they persist inside snapshots). Pass placeholder credentials in SDKs (e.g. `Credentials(token="placeholder-injected-by-atenet-egress")`) so `atenet-egress` injects real tokens out of band, or route LLM calls through an always-on gateway.
2. **MITM Trust Bundle:** When `EgressPolicy` uses `replaceHeaders` on HTTPS, mount `systemInfo` (`egress-mitm.ate.dev` + `system-roots.ate.dev`) and export `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` (Python) or `NODE_EXTRA_CA_CERTS` (Node.js).
3. **State Boundaries (`durableDir` vs RAM vs `/tmp`):** Keep user artifacts, cloned repos, and durable files inside `durableDir` (survives `MEMORY`, `ROOTFS`, and `v1 → v2` `VOLUMES` upgrades). Treat RAM as warm cache and keep large files out of `/tmp` (`tmpfs`, capped at half actor RAM).
4. **Eviction-Safe `SIGTERM` Handler:** `ateworker` forwards `SIGTERM` only to container PID 1 and gives 30 minutes to suspend before `SIGKILL`. PID 1 must **not exit** on `SIGTERM`; instead flush durable state and notify the external harness/gateway to invoke `SuspendActor` with `DURABILITY_MODE_SYNCHRONOUS` (`--mode=sync`).
5. **Golden Snapshot Determinism:** Values computed before `wakeupProbe` passes (UUIDs, PRNG seeds, boot tokens) are cloned identically into every Actor. Initialize per-tenant identifiers lazily on the first request.
6. **Reconnect & Clock-Jump Resilience:** Open TCP/DB/MCP sockets drop on suspend, and wall-clock time jumps forward on resume. Reconnect lazily and avoid relying solely on wall-clock deltas across suspend boundaries.

---

## Phase 2: Author & Validate `ate.dev/v1` Manifests

Consult [cli_and_state_cheatsheet.md](../../references/cli_and_state_cheatsheet.md) to avoid obsolete pre-1.0 fields (`v1alpha1`, `readyz`, `snapshotsConfig`, inline `sandboxConfig` in templates).

Key manifest rules:
- **Pin container images by `@sha256:` digest** in `ActorTemplate` so Golden Snapshots stay reproducible.
- **Label in-cluster client namespaces** with `ate.dev/api-access=true` if Pods inside the cluster call `api.ate-system:443`.
- **Match `WorkerPool` labels** via `workerSelector` on `ActorTemplate`; keep all Worker nodes behind one `ActorTemplate` on uniform CPU microarchitecture.
- **Do not set `snapshotConfig.storageLocation`** unless the cluster explicitly enables the `PerTemplateSnapshotLocation` preview gate; omit it to inherit `--snapshot-location`.

Before applying **any** YAML or JSON manifest, run the offline static validator:

```bash
bash "<plugin-dir>/scripts/ate_validate.sh" <path-to-manifest-or-dir>
```

Fix every `[ERROR]` (and review `[WARN]` items) before calling `kubectl apply` or `kubectl ate create`.

---

## Phase 3: Deploy & Verify End-to-End

1. Apply infrastructure CRDs with `kubectl` (`WorkerPool`, optional `SandboxConfig`), and verify `WORKER_STATE_ACTIVE`:
   ```bash
   kubectl apply -f workerpool.yaml
   kubectl ate get workers
   ```
2. Create tenant resources with `kubectl ate` (`Atespace`, `ActorTemplate`, `Actor`, `EgressPolicy`):
   ```bash
   kubectl ate create atespace <atespace>
   kubectl ate create actor-template -f actor-template.yaml
   ```
3. **Wait for Golden Snapshot readiness** before creating Actors (confirm `GOLDEN TAG` is populated and `ERROR` is empty):
   ```bash
   kubectl ate get actor-template <template> -a <atespace>
   ```
4. Create an Actor (starts in `ACTOR_STATE_SUSPENDED` at 0 compute), attach least-privilege `EgressPolicy`, and verify wake-up + suspend/resume:
   ```bash
   kubectl ate create actor <actor> --template=<template> -a <atespace>
   kubectl ate create egress-policy <actor> -a <atespace> -f egress-policy.yaml
   kubectl ate proxy actor <actor> 8000:80 -a <atespace>
   ```
5. Verify zero ambient credentials inside the sandbox and confirm `kubectl ate suspend actor <actor> -a <atespace> --mode=sync` frees the Worker slot cleanly.

---

## Need Deeper Upstream Detail?

For exact `ate-setup` flags, BYO PostgreSQL, CSI external volumes, or `microvm` vs `gvisor` limits, look up the matching raw Markdown page in [ate_docs_map.md](../../references/ate_docs_map.md).
