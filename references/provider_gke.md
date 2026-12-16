# GKE Provider Reference for Agent Substrate

> **Verified against:** Google Cloud GKE Agent Substrate documentation on **2026-12-15** ([About](https://docs.cloud.google.com/kubernetes-engine/ai-ml/about-agent-substrate), [Install](https://docs.cloud.google.com/kubernetes-engine/ai-ml/install-overview-substrate), [Design Infrastructure](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/design-substrate-infrastructure)).

Upstream `ate.dev` is Kubernetes-generic. When running Agent Substrate on **Google Kubernetes Engine (GKE)** (detected via `gce://` node `providerID`), follow these GKE-specific rules and sizing formulas.

## 1. GKE Platform Constraints (Note Worker-Pool Scope)

| Constraint | GKE Rule & Scope | Required / Recommended Configuration |
| :--- | :--- | :--- |
| **Cluster Mode** | GKE Autopilot and `podFamily` ComputeClasses are unsupported | **GKE Standard** only (requires privileged `atelet` DaemonSet) |
| **Version & Channel** | GKE `< 1.37` (or `1.36` without node replacement) and **Extended** release channel are unsupported | **GKE `1.37+`** on Rapid/Regular/Stable (`PodCertificateRequest` & `ClusterTrustBundle` GA) |
| **Machine Series (Worker pools only)** | `e2-*` mixed Intel/AMD VMs are **unsupported on Worker nodes** (breaks cross-worker `MEMORY` snapshots). **System-infra/Postgres node pools are explicitly exempt** per GKE install docs. Arm VMs do not support microVM nested virtualization. | Uniform x86 per `WorkerPool` (`c3-standard-4`, `n4-standard-4`, `c4`, or `n2-standard-4` with `--min-cpu-platform` pinned to one CPU generation per pool) |
| **Spot / Preemptible VMs** | **Avoid for stateful actors** (15s–2m preemption notice is much shorter than the 30m suspend window; actors not suspended in time crash) | Standard On-Demand / CUD / Reservations for stateful Worker pools |
| **GKE Sandbox (Worker pools only)** | Do **not** enable `--sandbox type=gvisor` or `nodePoolConfig.sandbox.type: microvm` on Worker node pools (taints block scheduling and conflict with Substrate's bundled runtime). Other non-Substrate pools in the cluster may still use GKE Sandbox. | Leave GKE Sandbox disabled on Agent Substrate Worker pools |
| **GPUs** | GPU device passthrough into Actor containers is unsupported (specifying `nvidia.com/gpu` only schedules Pods onto GPU-enabled nodes without passing the GPU device into Actor containers) | gVisor cannot snapshot live CUDA contexts |
| **Cloud Shell Install** | Do not run `substrate-gke/install.sh` source builds in Cloud Shell (exceeds 5 GB persistent disk) | Use prebuilt `ghcr.io/agent-substrate/substrate` images + remote Cloud Build, or install from a workstation/VM |

## 2. Cleanup Hazard: Orphaned 500 GiB PostgreSQL Disk & GCP Resources

Deleting a GKE cluster directly leaves behind the bundled **500 GiB Persistent Disk (`data-postgres-0`)** created by `ate-system`'s bundled PostgreSQL StatefulSet, which continues billing silently. Follow the GKE-documented teardown sequence:
1. Run `ate-setup delete ate-system` (removes Agent Substrate components, CRDs, cluster RBAC, the 500 GiB PostgreSQL disk, and the installer's kubeconfig) and **wait until no PV remains** for `ate-system/data-postgres-0`. If `ate-setup` is unavailable, `kubectl delete namespace ate-system` + waiting for PV release frees the disk, **but leaves behind `ate.dev` CRDs and cluster-scoped RBAC** that must be removed separately.
2. Run `./tools/cleanup-gcp` (pass `--keep-cluster` to retain the GKE cluster) or `make teardown` from `substrate-gke` — this also removes snapshot/asset GCS buckets, IAM bindings, service accounts, dashboards, and the Artifact Registry repository (plain `gcloud container clusters delete` only deletes the cluster).
3. Verify no lingering PostgreSQL disk remains (`gcloud compute disks list --filter="description~data-postgres-0"`).

## 3. IAM, Storage & STS Quota

- Enable **Workload Identity Federation for GKE** (`--workload-pool=${PROJECT_ID}.svc.id.goog`).
- Dedicated `ate-snapshot-transfer` GSA holds `roles/storage.objectAdmin` + `roles/storage.bucketViewer` on the snapshot bucket; `ate-api-server` KSA holds `roles/iam.serviceAccountTokenCreator` to mint per-actor scoped transfer tokens.
- MicroVM asset bucket (`<BUCKET>-assets`): grant `atelet` KSA `roles/storage.objectViewer`.
- **STS Quota (`Exchange token global requests`)**: Defaults to **6,000 req/min/project** (shared with GKE WIF). Estimate `60 × peak_resume_rate` (enable `sts.googleapis.com` to request a quota increase above ~100 resumes/sec).

## 4. Production Sizing & High Density

Full guide: [Design your infrastructure for Agent Substrate on GKE](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/design-substrate-infrastructure).

- **Peak formulas:**
  - `peak_running_actors = total_actors × average_active_fraction × burst_factor`
  - `slots_per_worker = min(max_actors, worker_memory / actor_memory, worker_cpu / actor_cpu)`
  - `total_workers = peak_running_actors / (slots_per_worker × 0.8)`
- **3-Tier Node Pool Isolation** (`--cordon-system-infra-components`):
  - `ate-postgres` (`ate.dev/workloadType=ate-postgres:NoSchedule`) — Burstable QoS, memory req=limit, omit CPU limit, SSD StorageClass (`dynamic-rwo`/`premium-rwo`).
  - `ate-system-infra` (`ate.dev/workloadType=ate-system-infra:NoSchedule`) — Guaranteed QoS on `atenet-router` & `ate-api-server` (`sum(poolMaxConns + 6) < postgres max_connections`).
  - Worker pools — uniform x86 nodes managed by custom `ComputeClass` + optional `CapacityBuffer`.
- **High-Density Kernel `sysctl` (> ~800 concurrent sandboxes/node):**
  - `fs.inotify.max_user_instances=65536`, `fs.inotify.max_user_watches=1048576`
  - `net.ipv4.neigh.default.gc_thresh1=4096`, `gc_thresh2=16384`, `gc_thresh3=32768`
- **Standby `CapacityBuffer` (`buffer.gke.io/standby-capacity`):** ~8% idle cost on `c3-standard-4` (~50–85s worker ready). Omit `ate.dev/kvm` from buffer `PodTemplate`, add `buffer.gke.io/standby-capacity-node-suspended:Exists` toleration to `atelet`, and avoid Local SSDs or >208 GB RAM shapes.
- **VPC IP Conservation:** Actors don't consume Pod IPs (only Worker Pods do). Set `--max-pods-per-node=16` or `32` on worker pools to stretch secondary Pod CIDRs.
- **Filestore Agent Volumes (v1.0 vs v1.1 Schema Note):** Multi-GB coding repos can reattach in `<100ms` via Filestore CSI (`filestore.csi.storage.gke.io`). Note the version change between releases: `v1.0.x` (and the [GKE Filestore guide](https://docs.cloud.google.com/filestore/docs/agent-substrate), which also still includes older `sandboxConfig`/`snapshotsConfig`/`readyz` snippets) uses the `CSIDriverConfig` CRD and `storage_class_name` on `ExternalVolumeTemplate`, whereas **`v1.1.0+`** replaced those with `kubectl ate` `CsiDriver` / `ExternalVolumeClass` resources and `volumes[].external.template.externalVolumeClass` behind the server-side `ExternalVolumes` preview gate — fetch `https://ate.dev/docs/guides/csi-volumes/index.md` for current `v1.1.x` syntax.

## 5. Cloud Logging & Managed Prometheus

- **Actor cross-pod timeline in Cloud Logging:** Match **both** `labels` and `jsonPayload` (`ateworker` / container logs populate `labels`, while `ateapi` and `atelet` emit `ate.actor.name` in `jsonPayload`):
  ```text
  resource.type="k8s_container"
  resource.labels.cluster_name="<CLUSTER>"
  (labels."ate.actor.name"="<ACTOR>" OR jsonPayload."ate.actor.name"="<ACTOR>")
  ```
- **Metrics cardinality:** Managed Prometheus cannot scrape Actors directly (shared sandbox IP/hostname). Put application metrics on the always-on gateway keyed by `template`/`outcome` — never `actor_id` or `session_id`.
