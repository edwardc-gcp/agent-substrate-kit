---
name: substrate-fleet
description: >-
  Run autonomous MicroVM coding-agent fleets, Per-Actor OIDC JWTs, Google Cloud
  Workload Identity Federation (RFC 8693 tokenExchange), zero-downtime JWT key
  rotation, and 4-phase control-plane rolling upgrades on CNCF Agent Substrate
  (`ate.dev`) on GKE. Use when deploying Cloud Hypervisor MicroVM WorkerPools,
  multi-container guest cgroup OOM isolation, per-Actor IAM federation, rotating
  `actor-id-jwt-pool` signing keys, or auditing version skew and upgrades.
compatibility: Requires `ate-kit`, `kubectl`, `kubectl-ate`, and `gcloud`.
---

# Autonomous MicroVM Fleets, Actor JWTs & Upgrades (`substrate-fleet`)

Operate production multi-runtime **CNCF Agent Substrate (`ate.dev`, `v1.1.x`)** fleets with **100% GA** primitives (no preview gates required, preserving full version-skew rollback guarantees).

---

## 1. Hybrid `gVisor` + `MicroVM` Fleet on GKE Nested Virtualization

Keep lightweight conversational Actors on dense `gvisor` Workers while routing untrusted code/build Actors onto Cloud Hypervisor **`microvm`** Workers in the same cluster:

- **GKE Custom `ComputeClass` (`cloud.google.com/v1`) for MicroVMs**:
  - Set `spec.priorityDefaults.enableNestedVirtualization: true` and top-level `spec.nodePoolConfig.imageType: cos_containerd` (note: `nodePoolConfig` is a top-level `spec` field in `cloud.google.com/v1`, NOT inside `spec.priorities[]`) with explicit uniform x86 `machineType` priorities (`c3-standard-4`, `n4-standard-4`, `n2-standard-4`).
  - Include high-density **unquoted integer** `sysctls` (`fs.inotify.max_user_instances: 65536`, `fs.inotify.max_user_watches: 1048576`, `net.ipv4.neigh.default.gc_thresh1/2/3: 4096/16384/32768`).
  - **MicroVM asset bucket prerequisite**: Ensure `gs://<BUCKET_NAME>-assets` exists with `atelet`'s GKE WIF identity granted `roles/storage.objectViewer`, and install with `--sandbox-classes=gvisor,microvm --storage-bucket-name <BUCKET_NAME>` (or `ate-setup deploy sandboxconfig --sandbox-classes=microvm` on existing clusters).
  - **Solve GKE NAP's `ate.dev/kvm` blind spot**: Pending MicroVM Worker Pods request `ate.dev/kvm: 1`, which `atelet` advertises only *after* a node boots—so NAP cannot scale a MicroVM pool from 0 nodes alone. Set `spec.minimumCapacity.targetNodeCount: 1` (with explicit `machineType` priorities), use a Standby `CapacityBuffer`, or pre-create a 0-node pool labeled `clusterautoscaler-nodetemplate-resources.ate.dev/kvm=4096`.
  - **Hard prohibitions**: Never set `spec.nodePoolConfig.sandbox.type: microvm` (that enables Kata Pod Sandbox with a blocking taint), never use `podFamily`, never use `e2-*`, and never use Spot VMs.
- **MicroVM `WorkerPool` (`ate.dev/v1`)**:
  - Set `spec.sandboxClasses: [{name: microvm}]`, `spec.workerImage` to digest-pinned `ateworker-microvm:v1.1.0`, `spec.template.nodeSelector: {cloud.google.com/compute-class: substrate-microvm}`, and request/limit `ate.dev/kvm: 1` on the worker container.
- **Multi-Container Guest Cgroup OOM Isolation**:
  - Unlike `gvisor` (one shared Sentry ignores per-container limits), `microvm` enforces `containers[].resources.limits` (`cpuMillicores` >= 10, `memoryBytes`, Actor total `>= 128 MiB`) inside the guest kernel. Place untrusted tests in a memory-capped `test-runner` sidecar so an OOM kills *only* `test-runner` while `agent` survives and reports cleanly!
  - **Multi-container `SIGTERM` eviction contract**: On Worker Pod drain, `ateworker-microvm` forwards `SIGTERM` to *every* container in the Actor, not just the primary container. Every sidecar container must also catch `SIGTERM` without exiting (otherwise it exits before suspend and fails its `wakeupProbe` on cross-pod `MEMORY` restore), and the primary `/readyz` `wakeupProbe` should clear any snapshotted `eviction_pending` flag on resume!

---

## 2. Per-Actor OIDC JWTs & Google Cloud WIF (`tokenExchange`)

Replace shared static SA tokens and CronJob refreshers with cryptographic per-Actor identities minted *outside* the sandbox by `atenet-egress`:

- **Internal Relying Parties (`actorJwt`)**:
  - Use `ate-kit egress allow-jwt <actor> -a <atespace> --host <svc> --port <p> --audience <aud> [--http] --wait` to inject `Authorization: Bearer <ES256 JWT>` carrying `sub: actor/<atespace>/<actor>`, `iss: https://idp.ate-system.svc`, and `actor.ate.dev`.
  - Relying parties verify `iss`, `aud`, `exp`/`nbf`, `sub.startsWith("actor/")` (rejecting `worker-for-actor/*`), and signature against `ate-idp-server` JWKS (`https://idp.ate-system.svc/openid/v1/jwks`, trusted via projected `servicedns.podcert.ate.dev/identity` `ClusterTrustBundle`).
- **Google Cloud Workload Identity Federation (`tokenExchange`, RFC 8693)**:
  - No public issuer domain required: export live JWKS with `ate-kit jwt jwks --out /tmp/ate-jwks.json` and create a GCP OIDC provider with `--issuer-uri="https://idp.ate-system.svc"`, `--jwk-json-path=/tmp/ate-jwks.json`, `--attribute-condition="assertion.sub.startsWith('actor/') && 'actor.ate.dev' in assertion"`, and `--attribute-mapping="google.subject=assertion.sub.extract('actor/{actor}'),attribute.atespace=assertion['actor.ate.dev'].atespace"`.
  - Grant least-privilege GCP IAM roles to a single Actor principal (`principal://iam.googleapis.com/projects/<NUM>/locations/global/workloadIdentityPools/<POOL>/subject/<atespace>/<actor>`)—never the whole pool!
  - Attach the RFC 8693 policy via `ate-kit egress allow-wif <actor> -a <atespace> --host storage.googleapis.com --project-number <NUM> --pool <POOL> --provider <PROV> --wait`.

---

## 3. Zero-Downtime Actor JWT Signing Key Rotation (`ate-kit jwt`)

Rotate `ate-system/actor-id-jwt-pool` without restarting a single MicroVM Actor:

1. Inspect active key: `ate-kit jwt list` (`kubectl ate admin list-jwt-keys --name actor-id-jwt-pool --secret-namespace ate-system`).
2. Add standby key (published in JWKS, not signing yet): `kubectl ate admin add-jwt-key --name actor-id-jwt-pool --secret-namespace ate-system`.
3. Poll `ate-kit jwt jwks --out /tmp/ate-jwks.json` until both old and new `kid`s appear (~1–2 min for kubelet Secret sync + `ate-idp-server` 1m reread).
4. **If using uploaded WIF JWKS**: run `gcloud iam workload-identity-pools providers update-oidc <PROV> --location=global --workload-identity-pool=<POOL> --jwk-json-path=/tmp/ate-jwks.json` *before* activating the new key.
5. Activate new key: `kubectl ate admin activate-jwt-key --name actor-id-jwt-pool --secret-namespace ate-system --key-id <NEW_KID>`. Wait for `ate-api-server` to pick it up (~1–2 min) and verify relying parties see `<NEW_KID>` (note: `atenet-egress` caches tokens until 1/3 lifetime remains; pass a shorter `expirationSeconds: 300` or send from an uncached actor to observe immediate switch).
6. After in-flight token expiry (up to 1h in prod), remove the old key (`remove-jwt-key --key-id <OLD_KID>`) and re-upload final JWKS to WIF.
- **Compromised key emergency**: skip waits — `add-jwt-key` → immediate `activate-jwt-key` → `remove-jwt-key` → `kubectl rollout restart deployment/atenet-egress -n ate-system`.

---

## 4. Parallel Fleet Dispatch & 4-Phase Control-Plane Upgrades

- **Parallel heterogeneous dispatch**: Use `ate-kit fleet dispatch --base-url http://127.0.0.1:8080 --tasks tasks.json --concurrency 3` to drive multiple coding Actors concurrently and summarize tests, OOM isolation, `pr-gate` `sub`/`kid`, and GCS WIF outcomes.
- **Version Skew & Rolling Upgrade Audit**: Run `ate-kit upgrade-plan` before any upgrade. Strict order:
  1. `podcertificate-controller`
  2. `atelet` DaemonSet (node by node — MUST complete before Step 3)
  3. Every `WorkerPool`'s `spec.workerImage` (running Actors get `SIGTERM` + 30m cooperative suspend window; never edit Deployments directly)
  4. `ate-api-server` + `ate-idp-server` (back up Postgres first!) → CRDs & `ate-controller` → `atenet` → `SandboxConfig` → remaining bundle (`--setup-csi=none`) → `kubectl-ate`.
- **Rollback rule**: Reverse order (`4 -> 3 -> 2 -> 1`), guaranteed **only when all `--preview` gates are disabled**.

## 5. Reference Sheets

- [provider_gke.md](../../references/provider_gke.md) — GKE nested virtualization ComputeClass, sysctls, and uniform x86 guardrails.
- [agent_contracts.md](../../references/agent_contracts.md) — Non-exit `SIGTERM` (`handle_exit`) and durable state invariants.
- [ate_docs_map.md](../../references/ate_docs_map.md) — Official `ate.dev` Sandbox Classes, Actor JWT, WIF, and Upgrade docs.
