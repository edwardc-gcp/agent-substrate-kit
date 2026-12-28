"""`ate-kit fleet`: dispatch heterogeneous parallel coding tasks across a fleet of Actors."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional


def _load_tasks(spec: str) -> List[Dict[str, Any]]:
  p = Path(spec)
  raw = p.read_text(encoding="utf-8") if p.is_file() else spec
  parsed = json.loads(raw)
  if isinstance(parsed, dict) and isinstance(parsed.get("tasks"), list):
    parsed = parsed["tasks"]
  if not isinstance(parsed, list) or not parsed:
    raise ValueError("Tasks payload must be a non-empty JSON array of task objects.")
  out: List[Dict[str, Any]] = []
  for idx, item in enumerate(parsed):
    if not isinstance(item, dict) or not item.get("actor"):
      raise ValueError(f"Task #{idx + 1} must be an object containing `actor`.")
    out.append(item)
  return out


def _execute_task(
    base_url: str,
    task: Dict[str, Any],
    default_path_template: str,
    default_method: str,
    timeout: float,
) -> Dict[str, Any]:
  actor = str(task["actor"])
  path = str(task.get("path") or default_path_template.format(actor=actor))
  method = str(task.get("method") or default_method).upper()
  url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
  body_obj = task.get("body")
  headers = {"Accept": "application/json"}
  if isinstance(task.get("headers"), dict):
    for k, v in task["headers"].items():
      headers[str(k)] = str(v)

  data: Optional[bytes] = None
  if body_obj is not None:
    if isinstance(body_obj, str):
      data = body_obj.encode("utf-8")
    else:
      data = json.dumps(body_obj).encode("utf-8")
    headers.setdefault("Content-Type", "application/json")

  req = urllib.request.Request(url, data=data, headers=headers, method=method)
  t0 = time.monotonic()
  status = 0
  err_msg = ""
  resp_json: Optional[Any] = None
  resp_text = ""
  try:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      status = int(resp.status)
      resp_text = resp.read().decode("utf-8", errors="replace")
  except urllib.error.HTTPError as exc:
    status = int(exc.code)
    try:
      resp_text = exc.read().decode("utf-8", errors="replace")
    except Exception:
      resp_text = str(exc)
    err_msg = f"HTTP {status}"
  except Exception as exc:
    err_msg = str(exc)

  latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
  if resp_text.strip():
    try:
      resp_json = json.loads(resp_text)
    except json.JSONDecodeError:
      resp_json = None

  return {
      "actor": actor,
      "ticket": str(task.get("ticket") or (body_obj.get("ticket") if isinstance(body_obj, dict) else "") or ""),
      "url": url,
      "status": status,
      "ok": 200 <= status < 300,
      "latency_ms": latency_ms,
      "error": err_msg,
      "response": resp_json if resp_json is not None else resp_text[:300],
  }


def run_fleet_dispatch(args) -> int:
  try:
    tasks = _load_tasks(args.tasks)
  except Exception as exc:
    print(f"[ERROR] Failed to load fleet tasks: {exc}", file=sys.stderr)
    return 2

  t_start = time.monotonic()
  results: List[Dict[str, Any]] = []
  workers = max(1, min(args.concurrency, len(tasks)))
  with ThreadPoolExecutor(max_workers=workers) as pool:
    fut_map = {
        pool.submit(
            _execute_task,
            args.base_url,
            task,
            args.path_template,
            args.method,
            args.timeout,
        ): idx
        for idx, task in enumerate(tasks)
    }
    ordered: Dict[int, Dict[str, Any]] = {}
    for fut in as_completed(fut_map):
      ordered[fut_map[fut]] = fut.result()
    results = [ordered[i] for i in range(len(tasks))]

  wall_ms = round((time.monotonic() - t_start) * 1000.0, 1)
  ok_count = sum(1 for r in results if r["ok"])
  fail_count = len(results) - ok_count

  report = {
      "base_url": args.base_url,
      "total": len(results),
      "ok": ok_count,
      "failed": fail_count,
      "wall_ms": wall_ms,
      "results": results,
  }

  if args.save_json:
    Path(args.save_json).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

  if args.json:
    print(json.dumps(report, indent=2))
  else:
    print(f"Agent Substrate Fleet Dispatch ({len(results)} task(s), concurrency={workers}, wall={wall_ms}ms)")
    print("=" * 78)
    print(f"  {'Actor':<18} {'Ticket':<10} {'HTTP':<6} {'Latency':>9}  Summary")
    print(f"  {'-' * 18} {'-' * 10} {'-' * 6} {'-' * 9}  {'-' * 28}")
    for r in results:
      summary = r["error"]
      if isinstance(r["response"], dict):
        resp = r["response"]
        bits = []
        if "tests_passed" in resp:
          bits.append(f"tests={'PASS' if resp['tests_passed'] else 'FAIL'}")
        if resp.get("pr_sub"):
          bits.append(f"sub={resp['pr_sub']}")
        if resp.get("jwt_kid"):
          bits.append(f"kid={str(resp['jwt_kid'])[:10]}")
        if resp.get("gcs_status"):
          bits.append(f"gcs={resp['gcs_status']}")
        if resp.get("oom_isolated") is not None:
          bits.append(f"oom_isolated={resp['oom_isolated']}")
        summary = " | ".join(bits) if bits else summary or "ok"
      print(
          f"  {r['actor']:<18} {r['ticket'] or '-':<10} {r['status']:<6} "
          f"{r['latency_ms']:>7.1f}ms  {summary}"
      )
    print("-" * 78)
    print(f"Overall: {ok_count}/{len(results)} OK | failed={fail_count} | wall={wall_ms}ms")

  if args.fail_on_error and fail_count > 0:
    return 1
  return 0
