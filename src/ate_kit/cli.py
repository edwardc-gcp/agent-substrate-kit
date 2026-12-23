"""Unified `ate-kit` CLI entry point for CNCF Agent Substrate."""

import argparse
from pathlib import Path
import subprocess
import sys
from typing import List, Optional

from ate_kit import __version__
from ate_kit.access_cmd import run_access_bind, run_access_get
from ate_kit.assets import references_dir, script_path
from ate_kit.benchmark_cmd import run_benchmark
from ate_kit.egress_cmd import run_egress_allow, run_egress_list
from ate_kit.runner import compare_template_volumes, parse_manifest_file
from ate_kit.setup_cmd import run_setup
from ate_kit.sizing_cmd import NODE_SHAPES, run_sizing
from ate_kit.teardown_cmd import run_teardown
from ate_kit.upgrade_cmd import run_upgrade


def _run_preflight(_args) -> int:
  p = script_path("ate_preflight.sh")
  return subprocess.run(["bash", str(p)], check=False).returncode


def _run_validate(args) -> int:
  p = script_path("ate_validate.py")
  rc = subprocess.run([sys.executable, "-B", str(p), *args.paths], check=False).returncode
  if args.compare_volumes:
    if len(args.paths) != 1:
      print("[ERROR] --compare-volumes requires exactly one target template file.", file=sys.stderr)
      return 2
    try:
      base_docs = parse_manifest_file(Path(args.compare_volumes))
      target_docs = parse_manifest_file(Path(args.paths[0]))
    except Exception as exc:
      print(f"[ERROR] Volume comparison failed to parse manifest: {exc}", file=sys.stderr)
      return 1
    if not base_docs or not target_docs:
      print("[ERROR] Both base and target template files must contain a valid ActorTemplate.", file=sys.stderr)
      return 1
    diffs = compare_template_volumes(base_docs[0], target_docs[0])
    if diffs:
      print("[ERROR] Volume/volumeMount mismatch vs base template:")
      for d in diffs:
        print(f"  - {d}")
      return 1
    print(f"[PASS] Volumes and volumeMounts match base template ({args.compare_volumes}).")
  return rc


def _run_triage(args) -> int:
  p = script_path("ate_triage.sh")
  cmd = ["bash", str(p), "--actor", args.actor, "--atespace", args.atespace]
  if args.worker_ns:
    cmd.extend(["--worker-ns", args.worker_ns])
  if args.token_file:
    cmd.extend(["--token-file", args.token_file])
  return subprocess.run(cmd, check=False).returncode


def _run_docs(_args) -> int:
  docs_map = references_dir() / "ate_docs_map.md"
  if not docs_map.is_file():
    print("[ERROR] Bundled ate_docs_map.md not found.", file=sys.stderr)
    return 1
  print(docs_map.read_text(encoding="utf-8"))
  return 0


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
      prog="ate-kit",
      description="CLI and skills for adopting, operating, hardening, and triaging CNCF Agent Substrate (ate.dev).",
  )
  parser.add_argument("--version", action="version", version=f"ate-kit {__version__}")
  sub = parser.add_subparsers(dest="command", required=True)

  # setup
  p_setup = sub.add_parser("setup", help="Install bundled skills into coding agents and verify cluster tools.")
  p_setup.add_argument("--dry-run", action="store_true", help="Preview skill install locations without writing.")
  p_setup.add_argument("--workspace", action="store_true", help="Install skills into the current project workspace.")
  p_setup.add_argument("--home", help=argparse.SUPPRESS)
  p_setup.set_defaults(func=run_setup)

  # preflight
  p_pre = sub.add_parser("preflight", help="Check Kubernetes >=1.37, CRDs, uniform x86 nodes, and ate-system.")
  p_pre.set_defaults(func=_run_preflight)

  # validate
  p_val = sub.add_parser("validate", help="Statically validate ate.dev/v1 manifests and optional v1/v2 volume parity.")
  p_val.add_argument("paths", nargs="+", help="YAML/JSON manifest files or directories.")
  p_val.add_argument(
      "--compare-volumes",
      metavar="BASE_TEMPLATE",
      help="Verify volumes and volumeMounts match a base ActorTemplate (required by UpdateActor).",
  )
  p_val.set_defaults(func=_run_validate)

  # upgrade
  p_upg = sub.add_parser("upgrade", help="Capacity-safe ActorTemplate v1->v2 upgrade with rollback Tag and --trace.")
  p_upg.add_argument("actor", help="Actor name to upgrade.")
  p_upg.add_argument("-a", "--atespace", required=True, help="Target Atespace.")
  p_upg.add_argument("--to-template", required=True, help="Target ActorTemplate name (e.g. triage-bot-v2).")
  p_upg.add_argument("--template-file", help="Path to new ActorTemplate manifest (validated & registered if missing).")
  p_upg.add_argument("--tag", help="Rollback Tag name (defaults to pre-upgrade-<actor>-<timestamp>).")
  p_upg.add_argument("--skip-tag", action="store_true", help="Skip creating a pre-upgrade rollback Tag.")
  p_upg.add_argument("--no-resume", action="store_true", help="Leave actor suspended after UpdateActor.")
  p_upg.add_argument("--wait-timeout", type=int, default=180, help="Seconds to wait for Golden Snapshot (default: 180).")
  p_upg.add_argument("--token-file", help="Path to bearer token for ate-api-server.")
  p_upg.add_argument("--dry-run", action="store_true", help="Validate & print ordered upgrade plan without mutating.")
  p_upg.add_argument("--json", action="store_true", help="Emit structured JSON output.")
  p_upg.set_defaults(func=run_upgrade)

  # egress
  p_eg = sub.add_parser("egress", help="Inspect or safely update live EgressPolicy rules.")
  eg_sub = p_eg.add_subparsers(dest="egress_cmd", required=True)

  p_eg_ls = eg_sub.add_parser("list", help="Show current EgressPolicy rules for an actor.")
  p_eg_ls.add_argument("actor", help="Actor name.")
  p_eg_ls.add_argument("-a", "--atespace", required=True, help="Target Atespace.")
  p_eg_ls.add_argument("--token-file", help="Path to bearer token for ate-api-server.")
  p_eg_ls.add_argument("--json", action="store_true", help="Emit JSON output.")
  p_eg_ls.set_defaults(func=run_egress_list)

  p_eg_allow = eg_sub.add_parser("allow", help="Add an HTTPS egress rule live (preserving uid/version concurrency).")
  p_eg_allow.add_argument("actor", help="Actor name.")
  p_eg_allow.add_argument("-a", "--atespace", required=True, help="Target Atespace.")
  p_eg_allow.add_argument("--host", required=True, help="Allowed HTTPS hostname (e.g. api.github.com).")
  p_eg_allow.add_argument("--port", type=int, action="append", help="Allowed port number (default: 443; repeatable).")
  p_eg_allow.add_argument(
      "--replace-header",
      action="append",
      help="Zero-Secrets header injection: `Header:Prefix:ate-secret://...` (repeatable).",
  )
  p_eg_allow.add_argument("--wait", action="store_true", help="Wait for DNS relay + egress gateway cache TTL.")
  p_eg_allow.add_argument("--wait-seconds", type=int, default=15, help="Cache convergence wait seconds (default: 15).")
  p_eg_allow.add_argument("--token-file", help="Path to bearer token for ate-api-server.")
  p_eg_allow.add_argument("--dry-run", action="store_true", help="Preview policy payload without mutating.")
  p_eg_allow.add_argument("--json", action="store_true", help="Emit JSON output.")
  p_eg_allow.set_defaults(func=run_egress_allow)

  # access
  p_acc = sub.add_parser("access", help="Manage OpenFGA AccessPolicy bindings and scoped JWT tokens.")
  acc_sub = p_acc.add_subparsers(dest="access_cmd", required=True)

  p_acc_get = acc_sub.add_parser("get", help="Show OpenFGA AccessPolicy for an Atespace.")
  p_acc_get.add_argument("-a", "--atespace", required=True, help="Target Atespace.")
  p_acc_get.add_argument("--token-file", help="Path to bearer token for ate-api-server.")
  p_acc_get.add_argument("--json", action="store_true", help="Emit JSON output.")
  p_acc_get.set_defaults(func=run_access_get)

  p_acc_bind = acc_sub.add_parser("bind", help="Bind a Kubernetes ServiceAccount to an OpenFGA role and mint token.")
  p_acc_bind.add_argument("-a", "--atespace", required=True, help="Target Atespace.")
  p_acc_bind.add_argument("--sa", required=True, help="ServiceAccount (`<ns>:<name>` or `<name>` in atespace ns).")
  p_acc_bind.add_argument("--role", required=True, choices=["viewer", "editor", "owner"], help="OpenFGA role.")
  p_acc_bind.add_argument("--create-sa", action="store_true", help="Create the Kubernetes ServiceAccount if missing.")
  p_acc_bind.add_argument("--token-out", help="Mint scoped JWT (`--audience api.ate-system.svc`) to this file path.")
  p_acc_bind.add_argument("--duration", default="2h", help="Minted token lifetime (default: 2h).")
  p_acc_bind.add_argument("--token-file", help="Admin bearer token file for updating AccessPolicy.")
  p_acc_bind.add_argument("--dry-run", action="store_true", help="Preview binding & token plan without mutating.")
  p_acc_bind.add_argument("--json", action="store_true", help="Emit JSON output.")
  p_acc_bind.set_defaults(func=run_access_bind)

  # triage
  p_tri = sub.add_parser("triage", help="Collect cross-plane RCA across Substrate, K8s Pods, EgressPolicy, and logs.")
  p_tri.add_argument("actor", help="Actor name to diagnose.")
  p_tri.add_argument("-a", "--atespace", required=True, help="Target Atespace.")
  p_tri.add_argument("--worker-ns", help="Kubernetes namespace hosting WorkerPool pods.")
  p_tri.add_argument("--token-file", help="Path to bearer token for ate-api-server.")
  p_tri.set_defaults(func=_run_triage)

  # teardown
  p_td = sub.add_parser("teardown", help="Ordered teardown preventing orphaned 500 GiB data-postgres-0 disks.")
  p_td.add_argument("-a", "--atespace", help="Tenant Atespace & K8s namespace to remove.")
  p_td.add_argument("--full-cluster", action="store_true", help="Also delete ate-system (waiting for PV) and GKE cluster.")
  p_td.add_argument("--cluster", help="GKE cluster name (used with --full-cluster).")
  p_td.add_argument("--location", help="GKE cluster zone/region.")
  p_td.add_argument("--project", help="GCP project ID (used for cluster delete and orphan disk check).")
  p_td.add_argument("--substrate-dir", default="/tmp/substrate", help="Path to substrate repo for ate-setup delete.")
  p_td.add_argument("--pv-timeout", type=int, default=180, help="Seconds to wait for data-postgres-0 PV deletion.")
  p_td.add_argument("--token-file", help="Path to bearer token for ate-api-server.")
  p_td.add_argument("--yes", action="store_true", help="Confirm destructive deletion (required unless --dry-run).")
  p_td.add_argument("--dry-run", action="store_true", help="Print ordered teardown plan without deleting.")
  p_td.add_argument("--json", action="store_true", help="Emit JSON output.")
  p_td.set_defaults(func=run_teardown)

  # sizing
  p_sz = sub.add_parser("sizing", help="Deterministic WorkerPool packing, snapshot I/O, and 3-way FinOps cost calculator.")
  p_sz.add_argument("--actors", type=int, required=True, help="Total registered Actors (e.g. 50 or 500).")
  p_sz.add_argument("--active-fraction", type=float, default=0.10, help="Average fraction of Actors running concurrently (default: 0.10).")
  p_sz.add_argument("--burst", type=float, default=2.5, help="Peak traffic burst multiplier (default: 2.5).")
  p_sz.add_argument("--turn-seconds", type=float, default=30.0, help="Average active seconds per resume before suspend (default: 30).")
  p_sz.add_argument("--actor-cpu", default="500m", help="Per-Actor CPU limit (e.g. 250m or 500m; default: 500m).")
  p_sz.add_argument("--actor-mem", default="512Mi", help="Per-Actor memory limit (e.g. 384Mi or 512Mi; default: 512Mi).")
  p_sz.add_argument("--worker-cpu", default="3", help="Per-Worker Pod CPU limit (default: 3 on a 4-vCPU node).")
  p_sz.add_argument("--worker-mem", default="10Gi", help="Per-Worker Pod memory limit (default: 10Gi on a 16-GiB node).")
  p_sz.add_argument("--max-actors", type=int, default=1000, help="ateworker --max-actors cap (default: 1000).")
  p_sz.add_argument("--headroom", type=float, default=0.8, help="Scheduling headroom factor (default: 0.8 = 20%% spare).")
  p_sz.add_argument("--node-shape", default="c3-standard-4", choices=sorted(NODE_SHAPES.keys()), help="Uniform x86 GKE node shape (default: c3-standard-4).")
  p_sz.add_argument("--hourly-node-cost", type=float, help="Override On-Demand USD/hr price per node.")
  p_sz.add_argument("--standby-cost-fraction", type=float, default=0.08, help="Suspended Standby CapacityBuffer cost ratio (default: 0.08).")
  p_sz.add_argument("--peak-hours-per-day", type=float, default=4.0, help="Hours/day burst buffer nodes run active (default: 4).")
  p_sz.add_argument("--workspace-mib", type=float, default=64.0, help="Average durable /workspace data per Actor in MiB (default: 64).")
  p_sz.add_argument("--compression-ratio", type=float, default=0.45, help="zstd snapshot compression ratio (default: 0.45).")
  p_sz.add_argument("--json", action="store_true", help="Emit structured JSON output.")
  p_sz.set_defaults(func=run_sizing)

  # benchmark
  p_bm = sub.add_parser("benchmark", help="Run concurrent multi-Actor HTTP waves and report P50/P95/P99 & 503 rates.")
  p_bm.add_argument("--base-url", required=True, help="Gateway base URL (e.g. http://127.0.0.1:8080).")
  p_bm.add_argument("--path-template", default="/actors/{actor}/triage", help="URL path template with {actor} placeholder.")
  p_bm.add_argument("--actors", help="Comma-separated Actor names (overrides --actor-prefix/--actor-count).")
  p_bm.add_argument("--actor-prefix", default="eng-", help="Actor name prefix when using --actor-count (default: eng-).")
  p_bm.add_argument("--actor-count", type=int, default=24, help="Number of sequential Actors to benchmark (default: 24).")
  p_bm.add_argument("--waves", type=int, default=3, help="Number of benchmark waves (default: 3).")
  p_bm.add_argument("--concurrency", type=int, default=12, help="Concurrent HTTP requests per wave (default: 12).")
  p_bm.add_argument("--wave-pause", type=float, default=2.5, help="Seconds to pause between waves (default: 2.5).")
  p_bm.add_argument("--method", default="POST", choices=["GET", "POST", "get", "post"], help="HTTP method (default: POST).")
  p_bm.add_argument("--body", help="JSON request body for POST requests.")
  p_bm.add_argument("--header", action="append", help="Extra HTTP header `Key: Value` (repeatable).")
  p_bm.add_argument("--target-header-atespace", help="Also set `ate-target-actor: <atespace>/<actor>` header.")
  p_bm.add_argument("--timeout", type=float, default=15.0, help="Per-request HTTP timeout in seconds (default: 15).")
  p_bm.add_argument("--save-json", help="Save full benchmark JSON report to this path.")
  p_bm.add_argument("--compare", help="Compare results against a previously saved baseline JSON file.")
  p_bm.add_argument("--fail-on-503", action="store_true", help="Exit 1 if any HTTP 503 response occurs.")
  p_bm.add_argument("--json", action="store_true", help="Emit structured JSON output.")
  p_bm.set_defaults(func=run_benchmark)

  # docs
  p_docs = sub.add_parser("docs", help="Print curated ate.dev raw Markdown documentation URLs.")
  p_docs.set_defaults(func=_run_docs)

  return parser


def main(argv: Optional[List[str]] = None) -> int:
  parser = build_parser()
  args = parser.parse_args(argv)
  return int(args.func(args))


if __name__ == "__main__":
  sys.exit(main())
