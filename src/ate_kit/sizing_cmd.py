"""`ate-kit sizing`: deterministic capacity, packing, and 3-way cost calculator."""

import json
import math
import re
import sys
from typing import Any, Dict, Optional

# Approximate us-central1 On-Demand list prices (USD/hr) & node allocatable
# resources for uniform x86 GKE Standard shapes supported by Agent Substrate.
# Override hourly pricing explicitly with --hourly-node-cost for custom CUDs.
NODE_SHAPES: Dict[str, Dict[str, float]] = {
    "c3-standard-4": {"vcpu": 4.0, "mem_gib": 16.0, "alloc_cpu": 3.5, "alloc_mem_mib": 12800.0, "hourly_usd": 0.2088},
    "c3-standard-8": {"vcpu": 8.0, "mem_gib": 32.0, "alloc_cpu": 7.5, "alloc_mem_mib": 27648.0, "hourly_usd": 0.4176},
    "n4-standard-4": {"vcpu": 4.0, "mem_gib": 16.0, "alloc_cpu": 3.5, "alloc_mem_mib": 12800.0, "hourly_usd": 0.1897},
    "n4-standard-8": {"vcpu": 8.0, "mem_gib": 32.0, "alloc_cpu": 7.5, "alloc_mem_mib": 27648.0, "hourly_usd": 0.3794},
    "n2-standard-4": {"vcpu": 4.0, "mem_gib": 16.0, "alloc_cpu": 3.5, "alloc_mem_mib": 12800.0, "hourly_usd": 0.1942},
    "n2-standard-8": {"vcpu": 8.0, "mem_gib": 32.0, "alloc_cpu": 7.5, "alloc_mem_mib": 27648.0, "hourly_usd": 0.3884},
}

HOURS_PER_MONTH = 730.0
GCS_STANDARD_USD_PER_GIB_MONTH = 0.02


def parse_cpu(val: str) -> float:
  raw = str(val).strip()
  if raw.endswith("m"):
    v = float(raw[:-1]) / 1000.0
  else:
    v = float(raw)
  if v <= 0:
    raise ValueError(f"CPU quantity must be positive: {val}")
  return v


def parse_memory_mib(val: str) -> float:
  raw = str(val).strip()
  m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]*)$", raw)
  if not m:
    raise ValueError(f"Invalid memory quantity: {val}")
  num = float(m.group(1))
  unit = m.group(2)
  factors = {
      "": 1.0,
      "Mi": 1.0,
      "MiB": 1.0,
      "M": 1000.0 * 1000.0 / (1024.0 * 1024.0),
      "MB": 1000.0 * 1000.0 / (1024.0 * 1024.0),
      "Gi": 1024.0,
      "GiB": 1024.0,
      "G": 1000.0 * 1000.0 * 1000.0 / (1024.0 * 1024.0),
      "GB": 1000.0 * 1000.0 * 1000.0 / (1024.0 * 1024.0),
  }
  if unit not in factors:
    raise ValueError(f"Unsupported memory unit `{unit}` in `{val}` (use Mi/Gi/MB/GB)")
  res = num * factors[unit]
  if res <= 0:
    raise ValueError(f"Memory quantity must be positive: {val}")
  return res


def compute_sizing(
    total_actors: int,
    active_fraction: float,
    burst_factor: float,
    turn_seconds: float,
    actor_cpu: float,
    actor_mem_mib: float,
    worker_cpu: float,
    worker_mem_mib: float,
    max_actors_per_worker: int = 1000,
    scheduling_headroom: float = 0.8,
    node_shape: str = "c3-standard-4",
    hourly_node_cost: Optional[float] = None,
    standby_cost_fraction: float = 0.08,
    peak_hours_per_day: float = 4.0,
    workspace_mib: float = 64.0,
    compression_ratio: float = 0.45,
) -> Dict[str, Any]:
  if total_actors <= 0:
    raise ValueError("total_actors must be > 0")
  if not (0 < active_fraction <= 1.0):
    raise ValueError("active_fraction must be in (0, 1]")
  if burst_factor < 1.0:
    raise ValueError("burst_factor must be >= 1.0")
  if turn_seconds <= 0:
    raise ValueError("turn_seconds must be > 0")
  if not (0 < scheduling_headroom <= 1.0):
    raise ValueError("scheduling_headroom must be in (0, 1]")
  if not (0 <= peak_hours_per_day <= 24.0):
    raise ValueError("peak_hours_per_day must be in [0, 24]")

  shape = NODE_SHAPES.get(node_shape, NODE_SHAPES["c3-standard-4"])
  node_hourly = hourly_node_cost if hourly_node_cost is not None else shape["hourly_usd"]

  cpu_slots = int(math.floor(worker_cpu / actor_cpu + 1e-9))
  mem_slots = int(math.floor(worker_mem_mib / actor_mem_mib + 1e-9))
  slots_per_worker = min(max_actors_per_worker, cpu_slots, mem_slots)
  if slots_per_worker <= 0:
    raise ValueError(
        f"Actor ({actor_cpu} CPU, {actor_mem_mib:.0f}Mi) does not fit inside "
        f"Worker ({worker_cpu} CPU, {worker_mem_mib:.0f}Mi)."
    )

  limiting_factor = "max_actors"
  if cpu_slots <= mem_slots and cpu_slots <= max_actors_per_worker:
    limiting_factor = "cpu"
  elif mem_slots <= cpu_slots and mem_slots <= max_actors_per_worker:
    limiting_factor = "memory"

  # Official GKE Agent Substrate sizing formulas (design-substrate-infrastructure):
  steady_running = total_actors * active_fraction
  peak_running = min(float(total_actors), steady_running * burst_factor)
  peak_resume_rate = peak_running / turn_seconds

  effective_slots = slots_per_worker * scheduling_headroom
  steady_workers = max(1, int(math.ceil(steady_running / effective_slots)))
  peak_workers = max(steady_workers, int(math.ceil(peak_running / effective_slots)))
  burst_standby_workers = max(0, peak_workers - steady_workers)

  # Snapshot storage and bandwidth (stores up to 2 snapshots per Actor in GCS)
  uncompressed_snap_mib = actor_mem_mib + workspace_mib
  compressed_snap_mib = uncompressed_snap_mib * compression_ratio
  gcs_stored_gib = (total_actors * 2.0 * compressed_snap_mib) / 1024.0
  gcs_monthly_usd = gcs_stored_gib * GCS_STANDARD_USD_PER_GIB_MONTH
  peak_gcs_bw_mibs = peak_resume_rate * compressed_snap_mib
  peak_node_disk_write_mibs = (2.0 * peak_resume_rate * uncompressed_snap_mib) / max(1, peak_workers)

  # Control plane sizing: ~4ms CPU per resume+suspend cycle, 0.65 headroom + 1 spare
  ate_api_cpu_needed = peak_resume_rate * 0.004
  ate_api_replicas = max(2, int(math.ceil(ate_api_cpu_needed / 0.65)) + 1)
  sts_quota_rpm_v10 = 60.0 * peak_resume_rate

  # 3-way monthly cost model (1 Worker Pod per node; Dedicated Pod-per-Actor packs on same node shape)
  node_monthly_usd = node_hourly * HOURS_PER_MONTH
  pods_per_dedicated_node = max(
      1,
      min(
          int(math.floor(shape["alloc_cpu"] / actor_cpu + 1e-9)),
          int(math.floor(shape["alloc_mem_mib"] / actor_mem_mib + 1e-9)),
      ),
  )
  dedicated_nodes = int(math.ceil(total_actors / pods_per_dedicated_node))
  dedicated_monthly_usd = dedicated_nodes * node_monthly_usd

  static_peak_monthly_usd = (peak_workers * node_monthly_usd) + gcs_monthly_usd

  peak_time_fraction = peak_hours_per_day / 24.0
  standby_time_fraction = 1.0 - peak_time_fraction
  burst_node_effective_factor = peak_time_fraction + (standby_time_fraction * standby_cost_fraction)
  base_plus_standby_monthly_usd = (
      (steady_workers * node_monthly_usd)
      + (burst_standby_workers * node_monthly_usd * burst_node_effective_factor)
      + gcs_monthly_usd
  )

  savings_vs_dedicated_pct = (
      ((dedicated_monthly_usd - base_plus_standby_monthly_usd) / dedicated_monthly_usd) * 100.0
      if dedicated_monthly_usd > 0 else 0.0
  )
  savings_vs_static_pct = (
      ((static_peak_monthly_usd - base_plus_standby_monthly_usd) / static_peak_monthly_usd) * 100.0
      if static_peak_monthly_usd > 0 else 0.0
  )

  return {
      "inputs": {
          "total_actors": total_actors,
          "active_fraction": active_fraction,
          "burst_factor": burst_factor,
          "turn_seconds": turn_seconds,
          "actor_cpu": actor_cpu,
          "actor_mem_mib": round(actor_mem_mib, 1),
          "worker_cpu": worker_cpu,
          "worker_mem_mib": round(worker_mem_mib, 1),
          "node_shape": node_shape,
          "hourly_node_cost_usd": round(node_hourly, 4),
          "standby_cost_fraction": standby_cost_fraction,
          "peak_hours_per_day": peak_hours_per_day,
      },
      "capacity": {
          "steady_running_actors": round(steady_running, 2),
          "peak_running_actors": round(peak_running, 2),
          "peak_resume_rate_per_sec": round(peak_resume_rate, 3),
          "slots_per_worker": slots_per_worker,
          "limiting_factor": limiting_factor,
          "scheduling_headroom": scheduling_headroom,
          "steady_workers": steady_workers,
          "peak_workers": peak_workers,
          "burst_standby_workers": burst_standby_workers,
          "ate_api_replicas": ate_api_replicas,
      },
      "storage_and_io": {
          "uncompressed_snapshot_mib": round(uncompressed_snap_mib, 1),
          "compressed_snapshot_mib": round(compressed_snap_mib, 1),
          "gcs_stored_gib": round(gcs_stored_gib, 2),
          "peak_gcs_bandwidth_mibs": round(peak_gcs_bw_mibs, 2),
          "peak_node_disk_write_mibs": round(peak_node_disk_write_mibs, 2),
          "sts_quota_rpm_if_v10_or_long_prefix": round(sts_quota_rpm_v10, 1),
      },
      "monthly_cost_usd": {
          "dedicated_pods_24x7": {
              "nodes": dedicated_nodes,
              "pods_per_node": pods_per_dedicated_node,
              "total_usd": round(dedicated_monthly_usd, 2),
          },
          "static_peak_substrate": {
              "nodes": peak_workers,
              "compute_usd": round(peak_workers * node_monthly_usd, 2),
              "gcs_usd": round(gcs_monthly_usd, 2),
              "total_usd": round(static_peak_monthly_usd, 2),
          },
          "base_plus_standby_buffer": {
              "base_nodes": steady_workers,
              "standby_buffer_nodes": burst_standby_workers,
              "gcs_usd": round(gcs_monthly_usd, 2),
              "total_usd": round(base_plus_standby_monthly_usd, 2),
              "savings_vs_dedicated_pct": round(savings_vs_dedicated_pct, 1),
              "savings_vs_static_peak_pct": round(savings_vs_static_pct, 1),
          },
      },
  }


def _print_human(res: Dict[str, Any]) -> None:
  inp = res["inputs"]
  cap = res["capacity"]
  io_s = res["storage_and_io"]
  cost = res["monthly_cost_usd"]
  ded = cost["dedicated_pods_24x7"]
  stat = cost["static_peak_substrate"]
  buf = cost["base_plus_standby_buffer"]

  print(f"Agent Substrate Capacity & FinOps Sizing ({inp['total_actors']} Actors on {inp['node_shape']})")
  print("=" * 74)
  print(f"Workload Peaks   : steady={cap['steady_running_actors']} running | peak={cap['peak_running_actors']} running | {cap['peak_resume_rate_per_sec']} resumes/s")
  print(
      f"Worker Packing   : {cap['slots_per_worker']} slots/worker "
      f"(limited by {cap['limiting_factor']}; actor={inp['actor_cpu']} CPU/{inp['actor_mem_mib']:.0f}Mi, "
      f"worker={inp['worker_cpu']} CPU/{inp['worker_mem_mib']:.0f}Mi)"
  )
  print(
      f"Worker Pool Plan : base={cap['steady_workers']} warm worker(s) + "
      f"standby_buffer={cap['burst_standby_workers']} node(s) = {cap['peak_workers']} peak worker(s) "
      f"(20% headroom, ate-api-server={cap['ate_api_replicas']} replicas)"
  )
  print(
      f"Snapshot & I/O   : ~{io_s['compressed_snapshot_mib']:.0f} MiB compressed/actor | "
      f"GCS={io_s['gcs_stored_gib']:.1f} GiB | peak GCS BW={io_s['peak_gcs_bandwidth_mibs']:.1f} MiB/s | "
      f"node disk write={io_s['peak_node_disk_write_mibs']:.1f} MiB/s"
  )
  print("")
  print(
      f"Monthly Cost Comparison (est. ${inp['hourly_node_cost_usd']:.4f}/hr per {inp['node_shape']}, "
      f"{inp['peak_hours_per_day']:.0f}h/day peak, {inp['standby_cost_fraction']*100:.0f}% standby):"
  )
  print(f"  {'Model':<38} {'Nodes':<14} {'Est. USD/mo':>12}")
  print(f"  {'-'*38} {'-'*14} {'-'*12}")
  print(f"  {'1. Dedicated Pod-per-Actor (24/7)':<38} {str(ded['nodes']) + ' always-on':<14} {'$' + format(ded['total_usd'], ',.2f'):>12}")
  print(f"  {'2. Static Peak Substrate Pool':<38} {str(stat['nodes']) + ' always-on':<14} {'$' + format(stat['total_usd'], ',.2f'):>12}")
  buf_nodes = f"{buf['base_nodes']} base + {buf['standby_buffer_nodes']} buf"
  print(f"  {'3. Base Pool + Standby CapacityBuffer':<38} {buf_nodes:<14} {'$' + format(buf['total_usd'], ',.2f'):>12}")
  print("")
  print(
      f"Savings (Model 3): {buf['savings_vs_dedicated_pct']:.1f}% vs. Dedicated Pods | "
      f"{buf['savings_vs_static_peak_pct']:.1f}% vs. Static Peak Pool"
  )
  if io_s["peak_node_disk_write_mibs"] > 290.0:
    print(
        "WARN: Peak node disk write exceeds default 100 GiB hyperdisk-balanced throughput (290 MiB/s); "
        "provision higher IOPS/throughput or mount a dedicated disk at /var/lib/ate/snapshots."
    )
  if io_s["sts_quota_rpm_if_v10_or_long_prefix"] > 6000.0:
    print(
        f"WARN: If running v1.0.x or >338-char snapshot prefixes, STS demand (~{io_s['sts_quota_rpm_if_v10_or_long_prefix']:.0f} rpm) "
        "exceeds the default 6,000 rpm quota (v1.1+ uses client-side token exchange)."
    )


def run_sizing(args) -> int:
  try:
    actor_cpu = parse_cpu(args.actor_cpu)
    actor_mem_mib = parse_memory_mib(args.actor_mem)
    worker_cpu = parse_cpu(args.worker_cpu)
    worker_mem_mib = parse_memory_mib(args.worker_mem)
    res = compute_sizing(
        total_actors=args.actors,
        active_fraction=args.active_fraction,
        burst_factor=args.burst,
        turn_seconds=args.turn_seconds,
        actor_cpu=actor_cpu,
        actor_mem_mib=actor_mem_mib,
        worker_cpu=worker_cpu,
        worker_mem_mib=worker_mem_mib,
        max_actors_per_worker=args.max_actors,
        scheduling_headroom=args.headroom,
        node_shape=args.node_shape,
        hourly_node_cost=args.hourly_node_cost,
        standby_cost_fraction=args.standby_cost_fraction,
        peak_hours_per_day=args.peak_hours_per_day,
        workspace_mib=args.workspace_mib,
        compression_ratio=args.compression_ratio,
    )
  except ValueError as exc:
    print(f"[ERROR] {exc}", file=sys.stderr)
    return 1

  if args.json:
    print(json.dumps(res, indent=2))
  else:
    _print_human(res)
  return 0
