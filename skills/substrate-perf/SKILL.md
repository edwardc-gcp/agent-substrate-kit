---
name: substrate-perf
description: >-
  Scale, benchmark, right-size, and defend SLOs for CNCF Agent Substrate (`ate.dev`)
  workloads on Kubernetes and GKE. Use when sizing WorkerPools and Actor limits,
  diagnosing 503 burst storms or high P95 restore latency, building an in-cluster
  mTLS gateway using `ate-target-actor`, tuning ASYNCHRONOUS local-disk caching vs.
  SYNCHRONOUS durability, configuring GKE custom ComputeClasses and Standby
  CapacityBuffers, or deploying Managed Prometheus SLO alerting rules.
compatibility: Requires `ate-kit`, `kubectl`, and `kubectl-ate`.
---

# Agent Substrate Performance, Sizing & FinOps (`substrate-perf`)

Right-size stateful agent fleets on **CNCF Agent Substrate (`ate.dev`, `v1.1.x`)** using measurable benchmarks (**Break → Measure → Tune → Re-benchmark**) instead of guesswork.

---

## 1. Deterministic Sizing & Cost Modeling (`ate-kit sizing`)

Never do mental unit math for Worker packing or GKE fleet costs. Always run `ate-kit sizing` first (implements the official GKE Agent Substrate sizing equations):

```bash
ate-kit sizing \
  --actors 50 --active-fraction 0.10 --burst 2.5 --turn-seconds 30 \
  --actor-cpu 500m --actor-mem 512Mi \
  --worker-cpu 3 --worker-mem 10Gi \
  --node-shape c3-standard-4
```

Core formulas enforced by `ate-kit sizing`:
- `peak_running_actors = total_actors * active_fraction * burst_factor`
- `peak_resume_rate = peak_running_actors / turn_seconds`
- `slots_per_worker = min(max_actors, floor(worker_mem / actor_mem), floor(worker_cpu / actor_cpu))`
- `total_workers = ceil(peak_running_actors / (slots_per_worker * 0.8))` (20% scheduling headroom)
- `ate-api-server` replicas: `ceil((peak_resume_rate * 0.004) / 0.65) + 1` (plus `sum(poolMaxConns + 6) < postgres max_connections`)
- Always leave CPU and RAM headroom on each node for the `atelet` DaemonSet and GKE system daemons (do not assign 100% of node allocatable resources to the Worker Pod).

---

## 2. Production Multi-Actor Ingress (`ate-target-actor` mTLS)

`kubectl ate proxy actor` opens one local tunnel per Actor and is **dev-only**. For 10–50+ concurrent Actors, deploy a single in-cluster gateway Deployment that dials `https://atenet-router.ate-system.svc:443` directly:

1. **Routing header**: Pass `ate-target-actor: <atespace>/<actor>` on every HTTP request; `Host` stays application authority and does not select the Actor.
2. **SPIFFE mTLS identity**: Mount a Kubernetes `projected` volume containing:
   - `clusterTrustBundle` (`signerName: servicedns.podcert.ate.dev/identity`, label `podcert.ate.dev/canarying: live`) as `ca.crt`
   - `podCertificate` (`signerName: podidentity.podcert.ate.dev/identity`, `keyType: ECDSAP256`) as `credential-bundle.pem`
   - `serviceAccountToken` (`audience: api.ate-system.svc`) as `token` (for calling `ate-api-server` to suspend idle Actors)
3. **Allowlist & NetworkPolicy**:
   - Ensure `atenet-router` includes `spiffe://cluster.local/ns/<ns>/sa/<gateway-sa>` in `--ingress-allowed-spiffe-ids`.
   - Label the gateway's namespace `ate.dev/api-access=true` so `ate-system` NetworkPolicy admits calls to `api.ate-system.svc:443`, and bind `<ns>:<gateway-sa>` to OpenFGA `editor` on the target Atespace.

---

## 3. Four Real Levers to Eliminate `503` Storms & Slash P95

Use `ate-kit benchmark` to capture a JSON baseline before tuning, then compare after:

```bash
ate-kit benchmark --base-url http://127.0.0.1:8080 --path-template /actors/{actor}/triage \
  --actor-prefix eng- --actor-count 24 --waves 3 --concurrency 12 \
  --wave-pause 2.5 --save-json /tmp/bench-baseline.json

# After tuning, compare directly against the baseline:
ate-kit benchmark --base-url http://127.0.0.1:8080 --path-template /actors/{actor}/triage \
  --actor-prefix eng- --actor-count 24 --waves 3 --concurrency 12 \
  --wave-pause 2.5 --compare /tmp/bench-baseline.json
```

Tune these four levers together:
1. **Right-size Actor & Worker limits (`slots_per_worker`)**: I/O-bound LLM agents rarely saturate 1 full vCPU. Moving from `1 CPU / 512Mi` on a `1 CPU / 1536Mi` Worker (`1 slot`) to `500m CPU / 512Mi` on a `3 CPU / 10Gi` Worker (`6 slots`, leaving ~1 vCPU / 6 GiB on a `c3-standard-4` node for `atelet` and GKE daemons) — or `250m CPU / 384Mi` (`12 slots`) — multiplies concurrency **6x–12x on the exact same VM**.
2. **Dual durability mode (`ASYNCHRONOUS` idle vs. `SYNCHRONOUS` eviction)**:
   - Routine idle suspends MUST use **`--mode=async`** (default): `atelet` writes to `/var/lib/ate` locally in milliseconds, delays GCS upload by `--snapshot-upload-delay` (`5m`), and keeps a local disk copy for `--snapshot-detach-delay` (`30m`) so returning Actors restore from local disk instead of downloading from GCS.
   - Eviction drains (`eviction_pending=true` after `SIGTERM`) MUST still use **`--mode=sync`** so state reaches GCS before the Worker Pod exits.
3. **Tune `IDLE_AFTER` inside Request Parking (`5s`)**: `atenet-router` parks requests up to `--parked-request-budget` (`5s`, `--parked-request-max=1024`). Set `IDLE_AFTER=2s` (not `30s` or `60s`) when burst demand exceeds running slots, while avoiding `<1s` thrashing during multi-turn tool calls.
4. **Prevent disk & STS bottlenecks at scale**: Default 100 GiB `hyperdisk-balanced` caps at 290 MiB/s (`2 * peak_resume_rate * snapshot_size / total_nodes`). Mount a dedicated disk at `/var/lib/ate/snapshots` or raise provisioned throughput when exceeding 290 MiB/s/node.

---

## 4. GKE Custom `ComputeClass` & Standby `CapacityBuffer`

For burst capacity without paying 100% 24/7 idle compute (see [provider_gke.md](../../references/provider_gke.md)):

- **Cluster prerequisite**: GKE Standard `1.37.1+` with node pool auto-creation (`--enable-autoprovisioning`) enabled.
- **Custom `ComputeClass` (`cloud.google.com/v1`)**:
  - Use **node-based** `ComputeClass` only (never `podFamily`, never `e2-*`, never Spot VMs for stateful Actors, never `nodePoolConfig.sandbox.type: microvm`).
  - Order uniform x86 priorities (`c3-standard-4`, `n4-standard-4`, `n2-standard-4`) with `nodePoolAutoCreation.enabled: true` and `nodePoolConfig.imageType: cos_containerd`.
  - Include high-density Linux `sysctl` settings in `priorityDefaults.nodeSystemConfig.linuxNodeConfig.sysctls` (`fs.inotify.max_user_instances: 65536`, `fs.inotify.max_user_watches: 1048576`, `net.ipv4.neigh.default.gc_thresh1/2/3: 4096/16384/32768`).
- **Standby `CapacityBuffer` (`autoscaling.x-k8s.io/v1beta1`)**:
  - Uses `provisioningStrategy: buffer.gke.io/standby-capacity` (~8% of active VM cost on `c3-standard-4` with 100 GiB boot disk; ~20–35s VM resume, ~50–85s Worker ready).
  - Reference a `PodTemplate` in the same namespace sized to **one Worker Pod's** CPU/memory requests (never include `ate.dev/kvm` in the buffer template; avoid Local SSDs or >208 GB RAM shapes).
  - Patch the `atelet` DaemonSet with a toleration for `buffer.gke.io/standby-capacity-node-suspended` (`operator: Exists`) so `atelet` initializes and prewarms `runsc` before suspension.
  - Verify suspended nodes with: `kubectl get nodes -o custom-columns='NAME:.metadata.name,SUSPENDED:.status.conditions[?(@.type=="Suspended")].status'`.
  - Before cluster teardown or `atelet` rolling upgrades, scale Standby `CapacityBuffer` replicas to `0` (or delete it) so suspended standby nodes are cleaned up cleanly.

---

## 5. Managed Prometheus (`ClusterRules`) & Cardinality Discipline

- **Never put `actor_id` or `session_id` on Prometheus metrics.** Emit gateway metrics keyed only by `outcome`, `suspend_mode`, or `template`.
- **Canonical Agent Substrate OTel metrics**:
  - Capacity SLI: `ate.actor.lifecycle.operation.duration_count` (`ate.actor.operation.name="resume"`, `error.type="ResourceExhausted"` — note Request Parking retries up to ~20x per parked flight)
  - Parking SLI: `atenet.router.parking.wait.duration` (`outcome="served"|"budget_exhausted"`), `atenet.router.parking.active`, `atenet.router.parking.rejected`
  - Restore latency: `ate.actor.restore.duration` and `atelet.snapshot.upload.duration`
  - WorkerPool convergence: `ate.workerpool.desired_workers` vs. `ate.workerpool.workers`
- **GMP `ClusterRules` (`monitoring.googleapis.com/v1`) quirks on GKE 1.37**:
  - GMP preserves dotted OTel metric names (use UTF-8 brace syntax `{"ate.actor.lifecycle.operation.duration_count", top_level_controller_name="ate-api-server", ...}`) and omits `_seconds` suffixes.
  - GMP rejects dotted OTel label names inside `sum by (...)` — use `label_replace` before grouping if aggregating by dotted attributes.

## 6. Reference Sheets

- [provider_gke.md](../../references/provider_gke.md) — GKE node isolation, ComputeClass, Standby CapacityBuffer, VPC IP conservation, and Cloud Logging filters.
- [agent_contracts.md](../../references/agent_contracts.md) — Eviction `SIGTERM`, `durableDir`, and idle-suspend invariants.
- [ate_docs_map.md](../../references/ate_docs_map.md) — Official `ate.dev` observability, SLOs, and Request Parking docs.
