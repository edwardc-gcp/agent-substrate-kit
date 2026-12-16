---
name: substrate-adopt
description: >-
  Onboards, refactors, and validates stateful AI agents (ADK, FastAPI, LangGraph,
  Go, Python, coding sandboxes) onto CNCF Agent Substrate (`v1.1.x`) using `ate-kit`
  across GKE, EKS, AKS, or Kind. Use when running preflight checks, implementing
  Zero-Secrets Egress, durableDir, eviction-safe SIGTERM (`uvicorn` `handle_exit`),
  or idle-suspend gateways, or authoring/validating `ate.dev/v1` manifests.
  Don't use for Day 2 upgrades or incident triage (use `substrate-ops`).
compatibility: Requires `ate-kit`, `kubectl`, and `kubectl-ate`.
---

# Agent Substrate Onboarding & Adoption (`substrate-adopt`)

Equip an existing or greenfield stateful AI agent to run cleanly on **CNCF Agent Substrate (`v1.1.x`)** using **`ate-kit`** (or `"<plugin-dir>/scripts/ate-kit"` when installed via `agy plugin install`).

---

## Phase 0: Cluster Preflight (`ate-kit preflight`)

Before creating resources or deploying workloads, run:

```bash
ate-kit preflight
```

`ate-kit preflight` auto-detects the cluster provider (`gke`, `kind`, `eks`, `aks`, `generic`) and verifies real `serverVersion >= 1.37`, `PodCertificateRequest` & `ClusterTrustBundle` APIs, `workerpools.ate.dev` CRDs, `ate-system` Pod health, and uniform x86/amd64 Worker nodes (exempting `ate-postgres` / `ate-system-infra` pools).

For GKE cluster creation and sizing details, read [provider_gke.md](../../references/provider_gke.md).

---

## Phase 1: Refactor Agent Code for the 6 Runtime Contracts

Read [agent_contracts.md](../../references/agent_contracts.md) and enforce all six invariants when authoring or upgrading agent code:

1. **Zero-Secrets Egress:** Sandboxes block `169.254.169.254` and all unlisted DNS (`NXDOMAIN`). Never place API keys or tokens in `ActorTemplate` `env` (they persist inside snapshots). Pass placeholder credentials in SDKs (e.g. `Credentials(token="placeholder-injected-by-atenet-egress")`) so `atenet-egress` injects real tokens out of band via `ate-secret://`.
2. **MITM Trust Bundle:** When `EgressPolicy` injects HTTPS headers (`replaceHeaders`), mount `systemInfo` (`egress-mitm.ate.dev` + `system-roots.ate.dev`) and export `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` (Python) or `NODE_EXTRA_CA_CERTS` (Node.js).
3. **State Boundaries (`durableDir` vs RAM vs `/tmp`):** Store user files, repos, and patches inside `durableDir` (e.g. `/workspace`) so they survive `MEMORY`, `ROOTFS`, and `v1 -> v2` `VOLUMES` upgrades. Keep large files out of `/tmp` (`tmpfs`, capped at half actor RAM).
4. **Eviction-Safe `SIGTERM` Handler (30-Minute Window):** `ateworker` forwards `SIGTERM` only to container PID 1 and waits up to 30 minutes for synchronous suspend. **PID 1 must NOT exit on `SIGTERM`.**
   - **Python / FastAPI (`uvicorn >= 0.29`, including `0.55.0`):** `Server.install_signal_handlers` was removed! Subclass `uvicorn.Server` and override **`handle_exit(self, sig, frame)`**:
     ```python
     class SubstrateServer(uvicorn.Server):
       def handle_exit(self, sig: int, frame) -> None:
         if sig == signal.SIGTERM:
           mark_eviction_pending()  # set flag, flush state, log JSON
           return                   # keep PID 1 alive for sync suspend
         super().handle_exit(sig, frame)
     ```
   - Never rely on default `CMD ["uvicorn", "app:app", ...]` — it exits immediately on `SIGTERM` and crashes the Actor during node drain or pod eviction.
5. **Golden Snapshot Determinism:** Values computed before `wakeupProbe` passes are cloned identically into every Actor. Initialize per-tenant IDs lazily on first request, and filter `__pycache__`/`.pyc` when reporting workspace files.
6. **Application-Owned Idle Suspend + Request Parking:** Agent Substrate never auto-suspends idle Actors. Pair an external gateway/harness that suspends idle Actors after `IDLE_AFTER` seconds (e.g. `2s` on a single-slot pool, leaving comfortable headroom inside `atenet-router`'s default `5s` parked-request budget) and immediately calls `kubectl ate suspend actor --mode=sync` whenever `GET /state` reports `eviction_pending: true`.

---

## Phase 2: Author & Validate `ate.dev/v1` Manifests (`ate-kit validate`)

Consult [cli_and_state_cheatsheet.md](../../references/cli_and_state_cheatsheet.md) to avoid obsolete pre-1.0 fields (`v1alpha1`, `readyz`, `snapshotsConfig`, inline `sandboxConfig`).

Key manifest rules:
- **Pin container images by `@sha256:` digest** in `ActorTemplate` (never `:latest`).
- **Keep `volumes` and `volumeMounts` identical** across `v1` and `v2` `ActorTemplate` revisions (`UpdateActor` rejects mismatches).
- **Match `WorkerPool` labels** via `workerSelector` and keep Worker nodes on uniform x86 CPU microarchitecture (never `e2-*`, never GKE Sandbox, never Spot VMs).

Validate every manifest before applying:

```bash
ate-kit validate manifests/
# When authoring a v2 ActorTemplate, verify volume parity against v1:
ate-kit validate manifests/actor-template-v2.yaml --compare-volumes manifests/actor-template-v1.yaml
```

Fix every `[ERROR]` and review `[WARN]` items before deploying.

---

## Phase 3: Deploy & Verify

1. Apply infrastructure CRDs (`kubectl apply -f workerpool.yaml`) and confirm `kubectl ate get workers` shows `WORKER_STATE_ACTIVE`.
2. Create tenant resources:
   ```bash
   kubectl ate create atespace <atespace>
   kubectl ate create actor-template -f actor-template.yaml
   kubectl ate get actor-template <template> -a <atespace>   # wait for GOLDEN TAG
   kubectl ate create actor <actor> --template=<template> -a <atespace>
   ```
3. Attach least-privilege egress via `ate-kit egress allow` (handles empty-policy creation cleanly):
   ```bash
   ate-kit egress allow <actor> -a <atespace> \
     --host aiplatform.googleapis.com --port 443 \
     --replace-header "Authorization:Bearer :ate-secret://k8s.io/default/agent-secrets/vertex-creds/token" \
     --wait
   ```
4. Open a proxy (`kubectl ate proxy actor <actor> 8101:80 -a <atespace>`), verify `/state` and `/chat`, and confirm `kubectl ate suspend actor <actor> -a <atespace> --mode=sync` frees the Worker slot cleanly.

For deeper upstream flags, run `ate-kit docs` or consult [ate_docs_map.md](../../references/ate_docs_map.md).
