---
name: substrate-ops
description: >-
  Operates, upgrades, hardens, triages, and safely tears down CNCF Agent Substrate (v1.1.x / v1.0.x)
  deployments across Kind, GKE, EKS, AKS, and generic Kubernetes clusters. Use for ActorTemplate
  v1->v2 rollouts, snapshot Tags and cloning, ACTOR_STATE_CRASHED recovery (revert), AccessPolicy
  RBAC (--token-file), dynamic EgressPolicy updates, idle-suspend / request parking tuning, 4-stage
  control-plane rolling upgrades, cross-pod log/trace RCA, and safe cluster cleanup. Don't use for
  initial agent code migration (use substrate-adopt) or GKE Agent Sandbox.
compatibility: Requires bash and kubectl (with kubectl-ate plugin). Helper scripts never require gcloud.
---

# Agent Substrate Day 2 Operations & Triage (`substrate-ops`)

Operate stateful Agent Substrate fleets safely in production across both Kubernetes CRDs (`kubectl`) and the Substrate control plane (`kubectl ate`).

## Path Resolution

Helper scripts and reference sheets live at the plugin root (two directories above this `SKILL.md`). Replace `<plugin-dir>` with that absolute path in every command — each shell call starts in a fresh subshell.

---

## Workflow 1: Safe `ActorTemplate` Upgrade (`v1 → v2`, Preserving `durableDir`)

`ActorTemplate` is immutable because its Golden Snapshot captures RAM for a specific `@sha256` digest. Upgrading an Actor automatically downgrades its next restore from `SNAPSHOT_FIDELITY_MEMORY` to `SNAPSHOT_FIDELITY_VOLUMES` (process restarts on `v2`; `durableDir` is preserved).

1. Validate the new template manifest (must declare the **same volumes and volume mounts** as `v1`):
   ```bash
   bash "<plugin-dir>/scripts/ate_validate.sh" actor-template-v2.yaml
   kubectl ate create actor-template -f actor-template-v2.yaml
   ```
2. Wait until `kubectl ate get actor-template <tmpl-v2> -a <atespace>` shows a populated `GOLDEN TAG` and empty `ERROR`.
3. Suspend the Actor synchronously and capture a **pre-upgrade rollback Tag** before mutating it:
   ```bash
   kubectl ate suspend actor <actor> -a <atespace> --mode=sync
   kubectl ate create tag pre-upgrade-<date> -a <atespace> --actor <actor>
   ```
4. Switch the Actor's template and verify `/readyz` plus `durableDir` preservation:
   ```bash
   kubectl ate update actor <actor> --template=<tmpl-v2> -a <atespace>
   kubectl ate resume actor <actor> -a <atespace> --trace
   ```
5. **Rollback if `v2` fails:** Create a recovery Actor from the Tag (`kubectl ate create actor <recovery> -a <atespace> --template <tmpl-v1> --tag pre-upgrade-<date>`) or suspend and switch back to `<tmpl-v1>`. Never delete a `Tag` while Actors created from it have not yet been suspended.

---

## Workflow 2: Crash Recovery (`ACTOR_STATE_CRASHED`) & Tag Cloning

- **Why Actors crash:** A Worker Pod was killed/preempted while hosting an active Actor, PID 1 exited on `SIGTERM`, or the 30-minute eviction window expired before synchronous suspend completed.
- **`resume` is rejected on crashed Actors.** Always revert to the last durable external snapshot first:
  ```bash
  kubectl ate revert actor <actor> -a <atespace>
  kubectl ate get actor <actor> -a <atespace>    # confirm ACTOR_STATE_SUSPENDED
  kubectl ate resume actor <actor> -a <atespace>
  ```
- **Clone for safe debugging:** Tag a suspended Actor (`--scope published` allows cross-Atespace cloning) and spawn an isolated debug copy:
  ```bash
  kubectl ate create tag repro-snap -a <atespace> --actor <actor>
  kubectl ate create actor debug-<actor> -a <atespace> --template <tmpl> --tag repro-snap
  ```

---

## Workflow 3: Production Security Hardening (`AccessPolicy` & Dynamic `EgressPolicy`)

- **Replace shared `ate-client`:** Running `kubectl ate` without `--token-file` acts as the shared global-owner `ate-client` identity. In shared/production clusters, issue least-privilege tokens and bind `viewer`/`editor`/`owner` roles per `Atespace` (OpenFGA roles are Atespace-scoped, not per-Actor):
  ```bash
  kubectl ate --token-file <admin.token> create access-policy -a <atespace> -f access-policy.yaml
  kubectl ate --token-file <user.token> get actors -a <atespace>
  ```
- **Update `EgressPolicy` without rebuilding templates:** Always dump existing YAML first so `metadata.uid` and `metadata.version` are preserved:
  ```bash
  kubectl ate get egress-policy <actor> -a <atespace> -o yaml > egress.yaml
  # edit rules in egress.yaml, then:
  kubectl ate update egress-policy <actor> -a <atespace> -f egress.yaml
  ```
  Allow ~5 seconds for `atenet-egress` cache refresh before re-testing.

---

## Workflow 4: Cross-Plane Incident Triage (`ate_triage.sh`)

Because Actors move across Worker Pods and span two control planes, **never debug with `kubectl logs <pod>` alone**. Collect a unified cross-plane snapshot first:

```bash
bash "<plugin-dir>/scripts/ate_triage.sh" --actor <actor> --atespace <atespace>
```

Then correlate symptoms to root cause:

| Symptom | First Check | Typical Root Cause & Fix |
| :--- | :--- | :--- |
| `502` / `NXDOMAIN` / DNS error from inside Actor | `kubectl ate get egress-policy <actor> -a <atespace> -o yaml` | Missing or misspelled hostname/port rule; add/update `EgressPolicy`. |
| `503` after `--parked-request-budget` (default `5s`, or `budget + 4–5s` if still resuming) | `kubectl ate get workers` & `kubectl ate top workers` | WorkerPool saturated and requests exceeded router parking budget; verify your gateway's idle-suspend loop is freeing idle Actors, increase `--parked-request-budget`, or scale `WorkerPool`. |
| `resume` fails with precondition error | `kubectl ate get actor <actor> -a <atespace>` | Actor is `ACTOR_STATE_CRASHED`; run `kubectl ate revert actor` first. |
| Process restarted (`boot_id` changed) unexpectedly | Check snapshot fidelity & node CPU types | Cross-machine-family fallback downgraded `MEMORY → ROOTFS`, or template changed (`VOLUMES`). Pin uniform CPU per `WorkerPool`. |
| Streaming response drops mid-flight | Check write stalls > 10s or gateway idle timer | Atunnel closes ingress connections after 10s stalled write, or application idle-suspender froze an Actor during a background task (add an app-level activity heartbeat). |
| Actor logs missing in Cloud Logging (GKE) | Check filter query | Match **both** `labels."ate.actor.name"` and `jsonPayload."ate.actor.name"` (`ateapi`/`atelet` emit actor identity in `jsonPayload`). See [provider_gke.md](../../references/provider_gke.md). |

To trace a single wake-up across `ateapi` → `atelet` → `ateworker`, run `kubectl ate --trace resume actor <actor> -a <atespace>` and search the printed `trace_id` in Cloud Trace / Jaeger / Logs Explorer.

---

## Workflow 5: Control-Plane Rolling Upgrades & Safe Teardown

- **4-Stage Control-Plane Upgrade:** Follow the exact skew order in [cli_and_state_cheatsheet.md](../../references/cli_and_state_cheatsheet.md) (`podcertificate-controller` → `atelet` → `WorkerPool` workers → `ate-api-server`/`atenet`/CRDs). Fetch `https://ate.dev/docs/guides/upgrade/index.md` (via [ate_docs_map.md](../../references/ate_docs_map.md)) for the exact `ate-setup` commands. Never skip a minor release, and avoid enabling server-side preview gates (`ate-setup --preview` / `ATE_PREVIEW`) if rollback guarantees are required.
- **Safe Teardown (Prevent Orphaned Storage & IAM):**
  1. Delete tenant workloads (`WorkerPool`s, tenant namespaces, Actors/Templates/Atespaces).
  2. **Delete `ate-system` first and wait for PV deletion:** On GKE, run `ate-setup delete ate-system` (removes Substrate components, CRDs, cluster RBAC, the 500 GiB PostgreSQL disk `data-postgres-0`, and the installer's kubeconfig) and wait until no PersistentVolume remains for `ate-system/data-postgres-0`. On generic clusters without `ate-setup`, `kubectl delete namespace ate-system` frees the PVC/PV, **but leaves behind `ate.dev` CRDs and cluster-scoped RBAC** that must be cleaned up separately.
  3. **Clean up GKE cluster & GCP resources:** Run `./tools/cleanup-gcp` (pass `--keep-cluster` if retaining the GKE cluster) or `make teardown` in `substrate-gke`, which removes the cluster, snapshot/asset buckets, IAM bindings, service accounts, dashboards, and image repository. Finally verify no lingering PostgreSQL disk remains (`gcloud compute disks list --filter="description~data-postgres-0"`).

---

## Production Scaling & GKE Sizing

For right-sizing formulas, `ComputeClass`, Standby `CapacityBuffer`, high-density `sysctl` (>800 sandboxes/node), STS 6,000 req/min quota, or Filestore Agent Volumes, consult [provider_gke.md](../../references/provider_gke.md) and [ate_docs_map.md](../../references/ate_docs_map.md).
