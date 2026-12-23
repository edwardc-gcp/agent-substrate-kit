"""`ate-kit benchmark`: zero-dependency multi-actor concurrency wave benchmarker."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request


def percentile(values: List[float], pct: float) -> float:
  if not values:
    return 0.0
  ordered = sorted(values)
  if len(ordered) == 1:
    return ordered[0]
  rank = (pct / 100.0) * (len(ordered) - 1)
  lo = int(math.floor(rank))
  hi = int(math.ceil(rank))
  if lo == hi:
    return ordered[lo]
  frac = rank - lo
  return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def _send_one(
    actor: str,
    url: str,
    method: str,
    body_bytes: Optional[bytes],
    headers: Dict[str, str],
    timeout: float,
) -> Dict[str, Any]:
  t0 = time.monotonic()
  status = 0
  err_msg = ""
  boot_id = None
  app_version = None
  eviction_pending = None
  try:
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      status = resp.status
      raw = resp.read().decode("utf-8", errors="replace")
      try:
        payload = json.loads(raw)
        if isinstance(payload, dict):
          boot_id = payload.get("boot_id")
          app_version = payload.get("app_version")
          eviction_pending = payload.get("eviction_pending")
      except json.JSONDecodeError:
        pass
  except urllib.error.HTTPError as exc:
    status = exc.code
    try:
      err_msg = exc.read().decode("utf-8", errors="replace").strip()[:160]
    except Exception:
      err_msg = str(exc)
  except Exception as exc:
    status = 0
    err_msg = f"{type(exc).__name__}: {exc}"[:160]

  latency_ms = (time.monotonic() - t0) * 1000.0
  return {
      "actor": actor,
      "status": status,
      "latency_ms": round(latency_ms, 2),
      "boot_id": boot_id,
      "app_version": app_version,
      "eviction_pending": eviction_pending,
      "error": err_msg,
  }


def summarize_samples(samples: List[Dict[str, Any]], wall_seconds: float) -> Dict[str, Any]:
  total = len(samples)
  latencies = [s["latency_ms"] for s in samples]
  ok_latencies = [s["latency_ms"] for s in samples if 200 <= s["status"] < 300]
  ok_count = len(ok_latencies)
  http_503_count = sum(1 for s in samples if s["status"] == 503)
  other_err_count = total - ok_count - http_503_count
  status_counts: Dict[str, int] = {}
  for s in samples:
    key = str(s["status"])
    status_counts[key] = status_counts.get(key, 0) + 1

  return {
      "requests": total,
      "ok_2xx": ok_count,
      "http_503": http_503_count,
      "other_errors": other_err_count,
      "http_503_rate_pct": round((http_503_count / total) * 100.0, 2) if total else 0.0,
      "error_rate_pct": round(((total - ok_count) / total) * 100.0, 2) if total else 0.0,
      "wall_seconds": round(wall_seconds, 2),
      "throughput_rps": round(total / wall_seconds, 2) if wall_seconds > 0 else 0.0,
      "latency_ms": {
          "p50": round(percentile(latencies, 50), 1),
          "p95": round(percentile(latencies, 95), 1),
          "p99": round(percentile(latencies, 99), 1),
          "max": round(max(latencies), 1) if latencies else 0.0,
      },
      "ok_latency_ms": {
          "p50": round(percentile(ok_latencies, 50), 1),
          "p95": round(percentile(ok_latencies, 95), 1),
          "p99": round(percentile(ok_latencies, 99), 1),
      },
      "status_counts": status_counts,
  }


def _resolve_actors(args) -> List[str]:
  if args.actors:
    actors = [a.strip() for a in args.actors.split(",") if a.strip()]
    if not actors:
      raise ValueError("--actors must list at least one actor name.")
    return actors
  if args.actor_count <= 0:
    raise ValueError("--actor-count must be > 0.")
  width = 2 if args.actor_count >= 10 else 1
  return [f"{args.actor_prefix}{i:0{width}d}" for i in range(1, args.actor_count + 1)]


def _print_report(report: Dict[str, Any], baseline: Optional[Dict[str, Any]]) -> None:
  overall = report["overall"]
  lat = overall["latency_ms"]
  cfg = report["config"]
  print(
      f"Agent Substrate Benchmark ({cfg['actor_count']} actors, {cfg['waves']} waves, "
      f"concurrency={cfg['concurrency']}, target={cfg['base_url']})"
  )
  print("=" * 78)
  for w in report["waves"]:
    wl = w["latency_ms"]
    print(
        f"  Wave {w['wave']}: {w['ok_2xx']}/{w['requests']} OK | "
        f"503={w['http_503']} ({w['http_503_rate_pct']:.1f}%) | "
        f"P50={wl['p50']:.0f}ms P95={wl['p95']:.0f}ms P99={wl['p99']:.0f}ms"
    )
  print("-" * 78)
  print(
      f"Overall : {overall['ok_2xx']}/{overall['requests']} OK | "
      f"503={overall['http_503']} ({overall['http_503_rate_pct']:.1f}%) | "
      f"other_err={overall['other_errors']} | {overall['throughput_rps']:.2f} req/s"
  )
  print(
      f"Latency : P50={lat['p50']:.0f}ms | P95={lat['p95']:.0f}ms | "
      f"P99={lat['p99']:.0f}ms | Max={lat['max']:.0f}ms"
  )

  if baseline and "overall" in baseline:
    b = baseline["overall"]
    bl = b["latency_ms"]
    print("")
    print("Before vs. After Comparison:")
    print(f"  {'Metric':<20} {'Before':>14} {'After':>14} {'Delta':>16}")
    print(f"  {'-'*20} {'-'*14} {'-'*14} {'-'*16}")

    def _row(label: str, old_v: float, new_v: float, unit: str) -> None:
      delta = new_v - old_v
      sign = "+" if delta > 0 else ""
      pct = f" ({delta / old_v * 100:+.0f}%)" if old_v > 0 else ""
      print(f"  {label:<20} {f'{old_v:.1f}{unit}':>14} {f'{new_v:.1f}{unit}':>14} {f'{sign}{delta:.1f}{unit}{pct}':>16}")

    _row("HTTP 503 Rate", b["http_503_rate_pct"], overall["http_503_rate_pct"], "%")
    _row("P50 Latency", bl["p50"], lat["p50"], "ms")
    _row("P95 Latency", bl["p95"], lat["p95"], "ms")
    _row("P99 Latency", bl["p99"], lat["p99"], "ms")
    _row("Throughput", b["throughput_rps"], overall["throughput_rps"], " rps")


def run_benchmark(args) -> int:
  try:
    actors = _resolve_actors(args)
  except ValueError as exc:
    print(f"[ERROR] {exc}", file=sys.stderr)
    return 2

  base_url = args.base_url.rstrip("/")
  method = args.method.upper()
  headers: Dict[str, str] = {"Accept": "application/json"}
  body_bytes: Optional[bytes] = None
  if args.body is not None:
    body_bytes = args.body.encode("utf-8")
    headers["Content-Type"] = "application/json"
  elif method == "POST":
    body_bytes = b"{}"
    headers["Content-Type"] = "application/json"

  for h in args.header or []:
    if ":" not in h:
      print(f"[ERROR] Invalid --header `{h}` (expected Key:Value).", file=sys.stderr)
      return 2
    k, v = h.split(":", 1)
    headers[k.strip()] = v.strip()

  baseline: Optional[Dict[str, Any]] = None
  if args.compare:
    comp_path = Path(args.compare)
    if not comp_path.is_file():
      print(f"[ERROR] Baseline JSON file not found: {comp_path}", file=sys.stderr)
      return 1
    baseline = json.loads(comp_path.read_text(encoding="utf-8"))

  all_samples: List[Dict[str, Any]] = []
  wave_summaries: List[Dict[str, Any]] = []
  total_t0 = time.monotonic()

  for wave_idx in range(1, args.waves + 1):
    w_t0 = time.monotonic()
    wave_samples: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
      futures = []
      for actor in actors:
        path = args.path_template.format(actor=actor)
        if not path.startswith("/"):
          path = "/" + path
        req_headers = dict(headers)
        if args.target_header_atespace:
          req_headers["ate-target-actor"] = f"{args.target_header_atespace}/{actor}"
        futures.append(
            pool.submit(_send_one, actor, base_url + path, method, body_bytes, req_headers, args.timeout)
        )
      for fut in as_completed(futures):
        wave_samples.append(fut.result())

    w_wall = time.monotonic() - w_t0
    summary = summarize_samples(wave_samples, w_wall)
    summary["wave"] = wave_idx
    wave_summaries.append(summary)
    all_samples.extend(wave_samples)

    if wave_idx < args.waves and args.wave_pause > 0:
      time.sleep(args.wave_pause)

  total_wall = time.monotonic() - total_t0
  overall = summarize_samples(all_samples, total_wall)
  report: Dict[str, Any] = {
      "config": {
          "base_url": base_url,
          "path_template": args.path_template,
          "method": method,
          "actor_count": len(actors),
          "waves": args.waves,
          "concurrency": args.concurrency,
          "wave_pause_seconds": args.wave_pause,
      },
      "overall": overall,
      "waves": wave_summaries,
  }
  if baseline and "overall" in baseline:
    b = baseline["overall"]
    report["comparison"] = {
        "before_http_503_rate_pct": b["http_503_rate_pct"],
        "after_http_503_rate_pct": overall["http_503_rate_pct"],
        "before_p95_ms": b["latency_ms"]["p95"],
        "after_p95_ms": overall["latency_ms"]["p95"],
        "before_p50_ms": b["latency_ms"]["p50"],
        "after_p50_ms": overall["latency_ms"]["p50"],
    }

  if args.save_json:
    out_path = Path(args.save_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

  if args.json:
    print(json.dumps(report, indent=2))
  else:
    _print_report(report, baseline)

  if args.fail_on_503 and overall["http_503"] > 0:
    return 1
  return 0
