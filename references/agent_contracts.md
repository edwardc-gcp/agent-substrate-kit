# Agent Code & Runtime Contracts for Agent Substrate

Running a standard container or agent framework (ADK, LangGraph, custom HTTP server, coding CLI) inside Agent Substrate requires respecting six runtime contracts. Violating them is the most common source of adoption failures.

## 1. Zero-Secrets Egress (No Ambient Cloud Credentials Inside the Sandbox)

- Sandboxes start with **default-deny networking** (unlisted DNS names return `NXDOMAIN`) and hold **zero** cloud keys or metadata server access (`169.254.169.254` is blocked).
- Never put API keys, OAuth tokens, or service account JSON in `ActorTemplate` `env` variables — template env vars are literal and persisted inside snapshots.
- **Pattern A (SDK supports explicit credentials, e.g. Python ADK / `google-genai`):** Pass a non-expiring placeholder credential (`Credentials(token="placeholder-injected-by-atenet-egress")`) so the SDK skips `google.auth.default()` / metadata probes; `atenet-egress` replaces the `Authorization` header out of band via `ate-secret://`.
- **Pattern B (Unmodified third-party CLIs/binaries):** Either route through an always-on broker/gateway outside the sandbox, or run a minimal local `GCE_METADATA_HOST` stub returning placeholder tokens for `atenet-egress` to replace.
- **MITM Trust Bundle:** When `atenet-egress` inspects/injects HTTPS headers (`replaceHeaders`), mount the `systemInfo` trust bundle (`egress-mitm.ate.dev` + `system-roots.ate.dev`) and wire `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` (Python), `NODE_EXTRA_CA_CERTS` (Node.js), or Go's system cert path.

## 2. State Boundaries: RAM vs Rootfs vs `durableDir` vs `/tmp`

| State Layer | Preserved on `MEMORY` restore? | Preserved on `ROOTFS` fallback (CPU mismatch)? | Preserved on `ActorTemplate v1 → v2` upgrade (`VOLUMES`)? |
| :--- | :---: | :---: | :---: |
| Process RAM (`InMemorySessionService`, heap) | Yes | No | No |
| Writable rootfs & `/run` | Yes | Yes | No |
| `/tmp` and `/dev/shm` (`tmpfs`, counts against actor memory limit!) | Yes | No | No |
| **`durableDir` (e.g. `/workspace`)** | **Yes** | **Yes** | **Yes** |

- Put user artifacts, cloned repos, patches, and durable checkpoints in `durableDir` (under gVisor, one `durableDir` per Actor; mount paths cannot target `/dev`, `/dev/pts`, `/proc`, or `/sys`).
- Keep ephemeral caches out of `/tmp` if they are large (`/tmp` is capped at half of actor memory and counts toward OOM).

## 3. Eviction & `SIGTERM` Contract (30-Minute Window)

When a Worker Pod is drained, rolled, or scaled down, `ateworker` forwards `SIGTERM` **only to the main process (PID 1)** of each container and gives the Actor 30 minutes to suspend before `SIGKILL`:
- PID 1 **must NOT exit** on `SIGTERM` (an exited process cannot be suspended and loses unsaved state immediately).
  - **Python / FastAPI (`uvicorn >= 0.29`, including `0.55.0`):** `uvicorn.Server.install_signal_handlers` was removed; `capture_signals()` routes `SIGTERM` directly to `Server.handle_exit(self, sig, frame)`. Subclass `uvicorn.Server` and override `handle_exit`: when `sig == signal.SIGTERM`, record/expose `eviction_pending` and `return` without setting `self.should_exit = True` (delegate `SIGINT` to `super().handle_exit(sig, frame)` for local runs).
- Because the sandbox holds no Substrate control-plane credentials, PID 1 should catch `SIGTERM`, flush buffers to `durableDir`, and expose/emit a drain signal to the external harness/gateway so the harness calls `SuspendActor` with **`DURABILITY_MODE_SYNCHRONOUS`** (`--mode=sync`).
- Do not rely on asynchronous suspend during eviction: async suspend buffers locally for `--snapshot-upload-delay` (default 5m) and is lost if the node disappears before upload completes.

## 4. Golden Snapshot Clone Determinism

Every Actor created from an `ActorTemplate` restores from the same Golden Snapshot. Any value computed **at process boot before `wakeupProbe` succeeds** (random `boot_id`, UUIDs, PRNG seeds, startup timestamps) will be identical across cloned Actors. Generate per-tenant IDs and session tokens lazily on the first request, not at startup.

## 5. Open Network Connections & Wall-Clock Jumps

- **Open TCP/DB/MCP sockets do not survive suspend/resume.** Implement lazy reconnect / retry with backoff for database pools, gRPC channels, and MCP servers after wake-up.
- **Sandbox wall-clock jumps forward** by the entire suspended duration upon resume. Do not base internal retry deadlines or idle loops solely on `time.Now()` deltas across potential suspend boundaries.
- **Atunnel 10-second write-stall rule:** On ingress, Atunnel closes the connection (ending all tunnels on it) if a write makes no progress for 10 seconds — stream or flush responses promptly.

## 6. Application-Owned Idle Suspension

Agent Substrate **never** auto-suspends idle Actors because only your application knows whether an Actor is idle or running background work. Implement an activity tracker in your gateway/orchestrator (for example, an application-level idle timeout such as `IDLE_AFTER` and a keep-alive heartbeat endpoint or `Touch` callback for background jobs that outlive a single HTTP request — these are application conventions, not built-in Substrate flags) so busy background jobs are not frozen mid-flight.
