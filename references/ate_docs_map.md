# Upstream & GKE Agent Substrate Documentation Map

> **Verified against:** `https://ate.dev/llms.txt` (`v1.1.x`) and Google Cloud GKE Agent Substrate docs on **2026-12-15**.

Agent Substrate publishes raw Markdown endpoints (`/index.md`) and an AI-optimized index at `https://ate.dev/llms.txt`. Fetch only the specific page you need rather than loading the entire `llms-full.txt` bundle.

## Discovery Entry Points

- **Compact AI index (~60 lines):** `https://ate.dev/llms.txt`
- **Full single-file bundle (fallback only):** `https://ate.dev/llms-full.txt`
- **Canonical gRPC API (`ateapi.proto`):** `https://github.com/agent-substrate/substrate/blob/main/api/ateapi/v1/ateapi.proto`
- **Canonical `WorkerPool` CRD (`ate.dev/v1`):** `https://github.com/agent-substrate/substrate/blob/main/manifests/ate-install/generated/ate.dev_workerpools.yaml`

## Upstream CNCF Docs (`https://ate.dev`)

| When you need details on... | Fetch raw Markdown URL |
| :--- | :--- |
| System architecture & component interaction | `https://ate.dev/docs/concepts/architecture/index.md` |
| Core terminology & component definitions | `https://ate.dev/docs/reference/glossary/index.md` |
| Exact `kubectl ate` subcommands, flags, columns | `https://ate.dev/docs/reference/kubectl-ate/index.md` |
| `WorkerPool`, `ActorTemplate`, `SandboxConfig`, eviction, snapshot paths | `https://ate.dev/docs/reference/api-guide/index.md` |
| Resource ownership & relationships | `https://ate.dev/docs/reference/resource-model/index.md` |
| `gvisor` vs `microvm` CPU/memory/tmpfs/snapshot differences | `https://ate.dev/docs/reference/sandbox-classes/index.md` |
| Component version compatibility & upgrade order | `https://ate.dev/docs/reference/version-skew-policy/index.md` |
| Preview feature gates (`--preview`) & rollback caveats | `https://ate.dev/docs/reference/preview-gates/index.md` |
| Local `kind` quickstart & `ate-setup` | `https://ate.dev/docs/get-started/quickstart/index.md` |
| `ate-setup` settings file, flags, env vars, storage layout | `https://ate.dev/docs/guides/operator-install/index.md` |
| Bundled vs bring-your-own PostgreSQL | `https://ate.dev/docs/guides/postgres/index.md` |
| SPIFFE mTLS & OIDC JWT authentication | `https://ate.dev/docs/guides/authentication/index.md` |
| OpenFGA `AccessPolicy`, roles, `--token-file` | `https://ate.dev/docs/guides/authorization/index.md` |
| `EgressPolicy` protocol rules (`http`, `https`, TLS passthrough) | `https://ate.dev/docs/guides/egress-traffic/index.md` |
| MITM CA trust bundle injection (`egress-mitm.ate.dev`) | `https://ate.dev/docs/guides/egress-trust-bundle/index.md` |
| Out-of-band `ate-secret://` credential injection | `https://ate.dev/docs/guides/egress-credential-injection/index.md` |
| Actor JWTs, federation, and signing key rotation | `https://ate.dev/docs/guides/actor-jwts/index.md` / `.../actor-jwt-key-rotation/index.md` |
| OpenTelemetry metrics, logs, traces, and SLO alerts | `https://ate.dev/docs/guides/observability/index.md` / `.../slos-and-alerts/index.md` |
| 4-stage control-plane rolling upgrade runbook | `https://ate.dev/docs/guides/upgrade/index.md` |
| Ingress/egress streaming timeouts & Atunnel 10s write stall rule | `https://ate.dev/docs/guides/dataplane-timeouts/index.md` |
| Request parking behavior (`--parked-request-budget`, default `5s`) | `https://ate.dev/docs/concepts/request-parking/index.md` |
| CSI external volumes & driver deployment (Preview) | `https://ate.dev/docs/guides/csi-volumes/index.md` / `.../csi-deployment/index.md` |
| Sharing one WorkerPool across multiple templates | `https://ate.dev/docs/tutorials/multi-template/index.md` |
| Multiplexing coding agents onto shared workers | `https://ate.dev/docs/tutorials/claude-code-multiplex/index.md` |

## Official GKE Agent Substrate Docs (`cloud.google.com`)

| When you need GKE-specific details on... | Official URL |
| :--- | :--- |
| Overview, GKE limits & IAM bindings | `https://docs.cloud.google.com/kubernetes-engine/ai-ml/about-agent-substrate` |
| Installing Agent Substrate on GKE (`substrate-gke`) | `https://docs.cloud.google.com/kubernetes-engine/ai-ml/install-overview-substrate` |
| Production sizing, 3-tier node pools, ComputeClass, CapacityBuffer, sysctl, STS | `https://docs.cloud.google.com/kubernetes-engine/docs/how-to/design-substrate-infrastructure` |
| Choosing between Agent Substrate and Agent Sandbox on GKE | `https://docs.cloud.google.com/kubernetes-engine/docs/concepts/machine-learning/agent-workloads` |
| Using Filestore agent volumes with Agent Substrate on GKE | `https://docs.cloud.google.com/filestore/docs/agent-substrate` |
