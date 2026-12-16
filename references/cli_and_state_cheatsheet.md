# Agent Substrate CLI, Schema & State Machine Cheatsheet (`v1.1.x`, with `v1.0.x` notes)

## 1. Two Control Planes (Do Not Conflate)

| Plane | Backing Store | CLI | Resources |
| :--- | :--- | :--- | :--- |
| **Cluster Infrastructure** | Kubernetes `etcd` (`ate.dev/v1` CRDs) | `kubectl` | `WorkerPool`, `SandboxConfig` (`v1.0.x` also shipped `CSIDriverConfig` CRD) |
| **Tenant / Actor Runtime** | PostgreSQL (`ate-api-server` gRPC) | `kubectl ate` | `Atespace`, `ActorTemplate`, `Actor`, `Tag`, `Worker`, `EgressPolicy`, `AccessPolicy`; **`v1.1.0+`** adds `CsiDriver`, `ExternalVolumeClass`, `ExternalVolume` |

- `kubectl get actor`, `kubectl get worker`, and `kubectl get actortemplate` return nothing — always use `kubectl ate get ...`.
- `kubectl get workerpool` and `kubectl get sandboxconfig` work with plain `kubectl`.
- In-cluster clients calling `api.ate-system:443` must run in a namespace labeled `ate.dev/api-access=true` (required by `ate-system` NetworkPolicies).

## 2. `v1.1.x` vs Obsolete Pre-1.0 Schema Traps

Models trained on older examples frequently emit pre-`v1.0.0` fields that fail validation on `v1.1.x` (and `v1.0.x`):

| Area | Obsolete (Do Not Emit) | Current `v1.1.x` |
| :--- | :--- | :--- |
| `WorkerPool` CRD apiVersion | `ate.dev/v1alpha1` | `ate.dev/v1` |
| Container readiness probe in `ActorTemplate` | `readyz` (seen in older / GKE Filestore doc examples) | `wakeupProbe` |
| Snapshot settings block in `ActorTemplate` | `snapshotsConfig` | `snapshotConfig` |
| Pool selection in `ActorTemplate` | `sandboxConfig` inside template | `workerSelector` (labels matching `WorkerPool`) |
| Actor resource limits | String quantities inside protojson | Integer `cpuMillicores` and `memoryBytes` |
| Template `snapshotConfig.storageLocation` | Always allowed | **Preview-gated** (`--preview=PerTemplateSnapshotLocation`); omit to inherit cluster `--snapshot-location` |
| Router ingress access | Open by default | Enforced via `--ingress-allowed-spiffe-ids` |

## 3. Actor State Machine & Recovery Rules

```text
create actor ──► ACTOR_STATE_SUSPENDED (0 compute, points at Golden Snapshot or --tag)
                       │  ▲
   resume / HTTP req   │  │  suspend (--mode=sync uploads immediately; default async buffers locally)
                       ▼  │
                 ACTOR_STATE_RUNNING (bound to one Worker Pod)
                       │
     worker killed /   │
     SIGTERM exit /    ▼
     30m timeout  ACTOR_STATE_CRASHED ──► `resume` REJECTED!
                       │
                       ▼  kubectl ate revert actor <name> -a <atespace>
                 ACTOR_STATE_SUSPENDED (rolls back to last external durable snapshot)
```

- **Upgrading an Actor (`v1 → v2`):** `ActorTemplate` is immutable. On constrained or 1-slot WorkerPools, **suspend the Actor (`--mode=sync`) and capture a rollback Tag BEFORE creating `v2`** so the temporary Golden Snapshot Actor has a free Worker slot. The new template must declare the exact same `volumes` and `volumeMounts`. Then run `kubectl ate update actor <name> --template=<new-tmpl> -a <atespace>` (or use `ate-kit upgrade`, which enforces this entire sequence automatically). On next wake, fidelity automatically downgrades from `SNAPSHOT_FIDELITY_MEMORY` to `SNAPSHOT_FIDELITY_VOLUMES` (fresh process on `v2` image; `durableDir` preserved).
- **Tags & Deletion Hazard:** `kubectl ate create tag <tag> -a <atespace> --actor <actor> [--scope published]` copies the suspended Actor's external snapshot. Never delete a `Tag` while Actors created from it have not yet been suspended (they become unrecoverable).

## 4. Essential `kubectl ate` Commands

```bash
# Inventory & live utilization
kubectl ate get atespaces
kubectl ate get actors -a <atespace>          # or -A for all atespaces
kubectl ate get workers [-n <ns>] [-a <atespace>] [-l <selector>] [--sandbox-class gvisor|microvm]
kubectl ate top workers                       # live CPU & memory of worker pods

# Templates & Actors
kubectl ate create atespace <atespace>
kubectl ate create actor-template -f template.yaml
kubectl ate get actor-template <name> -a <atespace> -o yaml
kubectl ate create actor <name> --template=<tmpl> -a <atespace> [--tag <tag>]
kubectl ate suspend actor <name> -a <atespace> --mode=sync
kubectl ate resume actor <name> -a <atespace> [--trace]
kubectl ate revert actor <name> -a <atespace>
kubectl ate update actor <name> --template=<tmpl-v2> -a <atespace>

# Proxy & cross-worker logs (`kubectl ate logs actor` has NO `--tail` flag; pipe to `tail`)
kubectl ate proxy actor <name> 8000:80 -a <atespace>
kubectl ate logs actor <name> -a <atespace> [-f] [--source=containers|lifecycle]

# Egress & Access Policies
# NOTE: `kubectl ate get egress-policy` exits 0 even when NO policy exists!
# Prefer `ate-kit egress allow` / `ate-kit access bind`, or check `.rules | length > 0`
# and allow up to 15s (5s DNS relay + 10s egress cache TTL) after live updates.
kubectl ate get egress-policy <actor> -a <atespace> -o yaml > policy.yaml
kubectl ate update egress-policy <actor> -a <atespace> -f policy.yaml
kubectl create token <sa> -n <ns> --audience api.ate-system.svc --duration=2h > user.token
kubectl ate --token-file <admin.token> create access-policy -a <atespace> -f access.yaml
```

## 5. Control-Plane 4-Stage Rolling Upgrade Order

Always follow the version skew order (`https://ate.dev/docs/guides/upgrade/index.md`):
1. `podcertificate-controller` (no actor impact)
2. `atelet` DaemonSet, one node at a time (no actor impact)
3. `WorkerPool` workers (running actors receive `SIGTERM` + 30-min suspend window)
4. `ate-api-server`, `ate-idp-server`, CRDs & `ate-controller`, `atenet`, `SandboxConfig`, remaining system bundle

- Patch releases within the same minor may be skipped; never skip a minor release (`1.2.x → 1.4.y` is unsupported).
- Enabling any **server-side** preview gate (`ate-setup --preview`, `ATE_PREVIEW`, or `preview:` in `ate-setup --config`) forfeits upgrade rollback guarantees. (`kubectl ate --preview` only sends the `Ate-Preview-Allowed: true` client header.)
