# Agent Substrate Guardrails

When working on **CNCF Agent Substrate (`ate.dev`)**:
1. **Two Control Planes**: Manage `WorkerPool` and `SandboxConfig` (`ate.dev/v1`) with `kubectl`, and `Atespace`, `ActorTemplate`, `Actor`, `Tag`, `EgressPolicy`, and `AccessPolicy` with `kubectl ate`. Do not confuse Agent Substrate with GKE Agent Sandbox (`SandboxTemplate`/`SandboxClaim`).
2. **Safety Invariants**: Never put literal secrets or mutable tags in `ActorTemplate`; keep Agent Substrate Worker pools off `e2-*` and GKE Sandbox (system-infra pools are exempt), avoid Spot VMs for stateful actors, and delete `ate-system` (releasing its PostgreSQL PV) before deleting an Agent Substrate cluster.
