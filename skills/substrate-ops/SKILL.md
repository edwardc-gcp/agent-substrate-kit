---
name: substrate-ops
description: >-
  Operates, upgrades, hardens, triages, and safely tears down CNCF Agent Substrate
  (`v1.1.x`) deployments using the `ate-kit` CLI across GKE, EKS, AKS, and Kind.
  Use for ActorTemplate v1->v2 rollouts (`ate-kit upgrade`), Tag cloning,
  `ACTOR_STATE_CRASHED` recovery (`revert`), OpenFGA `AccessPolicy` (`ate-kit access`),
  live `EgressPolicy` updates (`ate-kit egress`), cross-pod tracing and RCA
  (`ate-kit triage`), and safe teardown (`ate-kit teardown`).
  Don't use for initial agent code migration (use `substrate-adopt`).
compatibility: Requires `ate-kit`, `kubectl`, and `kubectl-ate`.
---

# Agent Substrate Day 2 Operations & Triage (`substrate-ops`)

Drive production Agent Substrate lifecycle operations safely through **`ate-kit`** (or `"<plugin-dir>/scripts/ate-kit"` when installed via `agy plugin install`), verifying every state transition across both Kubernetes (`kubectl`) and the Substrate control plane (`kubectl ate`).

---

## Workflow 1: Capacity-Safe `v1 -> v2` Upgrade (`ate-kit upgrade`)

`ActorTemplate` is immutable. On a constrained or 1-slot WorkerPool, creating `v2` while an Actor occupies the Worker slot deadlocks the temporary Golden Snapshot Actor. **`ate-kit upgrade` solves this automatically** by checking `volumes`/`volumeMounts` parity, suspending and tagging **before** registering `v2`, waiting for its Golden Snapshot, updating the Actor, and resuming with `--trace`:

```bash
# Preview plan and verify static rules + volume parity first
ate-kit upgrade <actor> -a <atespace> \
  --to-template <tmpl-v2> \
  --template-file actor-template-v2.yaml \
  --tag pre-v2-upgrade \
  --dry-run

# Execute atomic upgrade
ate-kit upgrade <actor> -a <atespace> \
  --to-template <tmpl-v2> \
  --template-file actor-template-v2.yaml \
  --tag pre-v2-upgrade
```

- On resume, fidelity drops from `SNAPSHOT_FIDELITY_MEMORY` to `SNAPSHOT_FIDELITY_VOLUMES` (fresh RAM on `v2`; `durableDir` such as `/workspace` is preserved byte-for-byte).
- **Verify graceful eviction on `v2`:** With user approval, delete the Worker Pod *without* `--force` (`kubectl delete pod <pod> -n <ns> --wait=false`). Confirm the Pod enters `Terminating` while `GET /state` flips `eviction_pending: true` and the Actor stays `RUNNING`, then call `kubectl ate suspend actor <actor> -a <atespace> --mode=sync` for zero-crash preservation.

---

## Workflow 2: Tag Cloning & Crash Recovery (`ACTOR_STATE_CRASHED`)

- **Clone from a point-in-time Tag:** `CreateActor --tag` must reference the same `ActorTemplate` under which the Tag was taken (restores live RAM at `SNAPSHOT_FIDELITY_MEMORY`):
  ```bash
  kubectl ate create actor <clone> -a <atespace> --template <tmpl-v1> --tag pre-v2-upgrade
  ate-kit egress allow <clone> -a <atespace> --host aiplatform.googleapis.com --port 443 \
    --replace-header "Authorization:Bearer :ate-secret://k8s.io/default/agent-secrets/vertex-creds/token" --wait
  kubectl ate resume actor <clone> -a <atespace>
  ```
- **Recovering a crashed Actor:** Direct `resume` is intentionally rejected on `ACTOR_STATE_CRASHED` (`FailedPrecondition`). Always confirm with the user before reverting (discards unsaved post-snapshot RAM):
  ```bash
  kubectl ate revert actor <actor> -a <atespace>
  kubectl ate resume actor <actor> -a <atespace>
  ```
- Never delete a `Tag` while Actors created from it have not yet been suspended.

---

## Workflow 3: Least-Privilege OpenFGA (`ate-kit access`) & Live Egress (`ate-kit egress`)

- **Replace shared global admin `ate-client`:** Kubernetes RBAC does not authorize `ate-api-server`. Bind a scoped OpenFGA `AccessPolicy` (`viewer`, `editor`, or `owner`) and mint a short-lived JWT (`--audience api.ate-system.svc`):
  ```bash
  ate-kit access bind -a <atespace> \
    --sa <atespace>:triage-viewer \
    --role viewer \
    --create-sa \
    --token-out /tmp/triage-viewer.token \
    --duration 2h

  # Verify least privilege: read passes, mutating suspend returns PermissionDenied
  kubectl ate --token-file /tmp/triage-viewer.token get actors -a <atespace>
  kubectl ate --token-file /tmp/triage-viewer.token suspend actor <actor> -a <atespace>
  ```
- **Live `EgressPolicy` update (zero restart):** Never append fragile YAML by hand or rely on `kubectl ate get egress-policy` exit codes (it exits `0` even when no policy exists!). Use `ate-kit egress allow`, which preserves `metadata.uid`/`version` and waits for the 5s DNS relay + 10s egress cache TTL:
  ```bash
  ate-kit egress allow <actor> -a <atespace> --host api.github.com --port 443 --wait
  ```

---

## Workflow 4: Cross-Plane Incident Triage (`ate-kit triage`)

Because Actors migrate across Worker Pods and Prometheus forbids high-cardinality `ate.actor.name` labels, never debug with `kubectl logs <pod>` alone. Run:

```bash
ate-kit triage <actor> -a <atespace> --worker-ns <k8s-ns>
```

Correlate findings across planes:

| Symptom | Root Cause & Remediation |
| :--- | :--- |
| `ACTOR_STATE_CRASHED` / `FailedPrecondition` on resume | Worker Pod killed or PID 1 exited on `SIGTERM`. Confirm with user, run `kubectl ate revert actor`, then `resume`. |
| `502` / `NXDOMAIN` / `[EGRESS WARNING]` | Missing or broken `EgressPolicy` rule. Fix with `ate-kit egress allow ... --wait` (or recreate clean policy). |
| `503` after ~5s under contention | WorkerPool saturated beyond `atenet-router`'s default 5s parked-request budget. Verify idle-suspend gateway (`IDLE_AFTER <= 2s` on 1-slot pools) or scale `WorkerPool`. |
| Need cross-pod timeline | Run `kubectl ate --trace resume actor <actor> -a <atespace>` and query Cloud Logging with `labels."ate.actor.name"` OR `jsonPayload."ate.actor.name"` (see [provider_gke.md](../../references/provider_gke.md)). |

Note: `kubectl ate logs actor <actor>` has **no `--tail` flag** and streams only while `RUNNING` (pipe to `tail`).

---

## Workflow 5: Safe Ordered Teardown (`ate-kit teardown`)

Deleting a GKE cluster before removing `ate-system` and releasing the `data-postgres-0` PV leaks a billable **500 GiB Compute Engine Persistent Disk**. Always preview first and require explicit user approval before passing `--yes`:

```bash
# 1. Preview exact teardown plan
ate-kit teardown -a <atespace> --full-cluster \
  --cluster <cluster> --location <zone> --project <project-id> --dry-run

# 2. Execute after user confirmation (blocks cluster delete until data-postgres-0 PV is gone)
ate-kit teardown -a <atespace> --full-cluster \
  --cluster <cluster> --location <zone> --project <project-id> --yes
```

For 4-stage control-plane rolling upgrades, consult [cli_and_state_cheatsheet.md](../../references/cli_and_state_cheatsheet.md) and `ate-kit docs`.
