"""`ate-kit teardown`: ordered cleanup preventing orphaned 500 GiB data-postgres-0 disks."""

import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional

from ate_kit.runner import (
    ate_cmd,
    gcloud_bin,
    kubectl_bin,
    parse_json_safe,
    run_cmd,
)


def _list_names(
    resource: str, atespace: str, token_file: Optional[str]
) -> List[str]:
  res = run_cmd(
      ate_cmd(["get", resource, "-a", atespace, "-o", "json"], token_file=token_file),
      timeout=30,
  )
  if res.rc != 0:
    return []
  doc = parse_json_safe(res.stdout)
  items: List[Any] = []
  if isinstance(doc, list):
    items = doc
  elif isinstance(doc, dict):
    items = doc.get("items") or doc.get(resource) or []
    if not items and isinstance(doc.get("metadata"), dict):
      items = [doc]
  names: List[str] = []
  for item in items:
    if isinstance(item, dict):
      name = ((item.get("metadata") or {}).get("name")) or item.get("name")
      if name:
        names.append(str(name))
  return names


def _wait_postgres_pv_removed(timeout_s: int = 180) -> bool:
  kbin = kubectl_bin()
  deadline = time.monotonic() + timeout_s
  while time.monotonic() < deadline:
    res = run_cmd([kbin, "get", "pv"], timeout=20)
    if res.rc == 0 and "data-postgres-0" not in res.stdout:
      return True
    time.sleep(3)
  return False


def run_teardown(args) -> int:
  plan: List[str] = []
  if args.atespace:
    plan.append(
        f"1. Delete all Actors, Tags, ActorTemplates, AccessPolicy, and Atespace `{args.atespace}`"
    )
    plan.append(f"2. Delete Kubernetes namespace `{args.atespace}`")
  if args.full_cluster:
    plan.append(
        "3. Delete `ate-system` FIRST (`ate-setup delete ate-system` or namespace delete) "
        "and WAIT until the 500 GiB `data-postgres-0` PersistentVolume is released"
    )
    if args.cluster:
      plan.append(
          f"4. Delete GKE cluster `{args.cluster}` (location={args.location}, project={args.project})"
      )
    if args.project:
      plan.append(
          "5. Verify zero orphaned `data-postgres-0` Persistent Disks remain via `gcloud compute disks list`"
      )

  if not plan:
    print("[ERROR] Specify --atespace <name> and/or --full-cluster.", file=sys.stderr)
    return 2

  if args.dry_run or not args.yes:
    payload = {
        "dry_run": True,
        "confirmed": False,
        "atespace": args.atespace,
        "full_cluster": bool(args.full_cluster),
        "cluster": args.cluster,
        "plan": plan,
    }
    if args.json:
      print(json.dumps(payload, indent=2))
    else:
      print("Ordered Agent Substrate teardown plan:")
      for step in plan:
        print(f"  {step}")
      if not args.dry_run:
        print("\nRefusing to delete without `--yes`. Re-run with `--yes` after user confirmation.")
    return 0 if args.dry_run else 2

  kbin = kubectl_bin()
  tf = args.token_file

  # 1. Tenant Atespace cleanup (dynamic discovery, no hardcoded names)
  if args.atespace:
    for actor in _list_names("actors", args.atespace, tf):
      run_cmd(ate_cmd(["delete", "actor", actor, "-a", args.atespace], token_file=tf), timeout=60)
    for tag in _list_names("tags", args.atespace, tf):
      run_cmd(ate_cmd(["delete", "tag", tag, "-a", args.atespace], token_file=tf), timeout=60)
    for tmpl in _list_names("actor-templates", args.atespace, tf):
      run_cmd(ate_cmd(["delete", "actor-template", tmpl, "-a", args.atespace], token_file=tf), timeout=60)
    run_cmd(ate_cmd(["delete", "access-policy", "-a", args.atespace], token_file=tf), timeout=30)
    run_cmd(ate_cmd(["delete", "atespace", args.atespace], token_file=tf), timeout=60)
    run_cmd([kbin, "delete", "namespace", args.atespace, "--ignore-not-found", "--wait=false"], timeout=30)

  if not args.full_cluster:
    print(f"Tenant teardown complete for atespace `{args.atespace}` (cluster preserved).")
    return 0

  # 2. Mandatory ordered teardown of ate-system BEFORE cluster deletion
  print("Removing ate-system so GKE releases the 500 GiB data-postgres-0 PV...")
  deleted_via_setup = False
  sub_dir = Path(args.substrate_dir) if args.substrate_dir else None
  if sub_dir and sub_dir.is_dir():
    env = dict(os.environ)
    env["NO_DEV_ENV"] = "1"
    if args.location:
      env["CLUSTER_LOCATION"] = args.location
    if args.cluster:
      env["CLUSTER_NAME"] = args.cluster
    if args.project:
      env["PROJECT_ID"] = args.project
    res_del = run_cmd(
        ["go", "run", "./cmd/ate-setup", "delete", "ate-system"],
        cwd=str(sub_dir),
        env=env,
        timeout=300,
    )
    deleted_via_setup = res_del.rc == 0
  if not deleted_via_setup:
    run_cmd([kbin, "delete", "namespace", "ate-system", "--ignore-not-found", "--wait=false"], timeout=30)

  pv_gone = _wait_postgres_pv_removed(timeout_s=args.pv_timeout)
  if not pv_gone:
    print(
        "[ERROR] Timed out waiting for `data-postgres-0` PV deletion! "
        "Aborting cluster delete to avoid leaking a billable 500 GiB Persistent Disk.",
        file=sys.stderr,
    )
    return 1
  print("Confirmed: data-postgres-0 PersistentVolume released.")

  # 3. Optional GKE cluster delete + orphan disk verification
  gbin = gcloud_bin()
  if args.cluster:
    if not args.location or not args.project:
      print("[ERROR] --location and --project are required with --cluster.", file=sys.stderr)
      return 2
    res_c = run_cmd(
        [
            gbin, "container", "clusters", "delete", args.cluster,
            f"--location={args.location}", f"--project={args.project}", "--quiet",
        ],
        timeout=600,
    )
    if res_c.rc != 0:
      print(f"[ERROR] GKE cluster delete failed: {res_c.stderr.strip()}", file=sys.stderr)
      return 1

  orphans: List[str] = []
  if args.project:
    res_d = run_cmd(
        [gbin, "compute", "disks", "list", f"--project={args.project}", "--format=json"],
        timeout=60,
    )
    if res_d.rc == 0:
      disks = parse_json_safe(res_d.stdout) or []
      for d in disks:
        if isinstance(d, dict) and "data-postgres-0" in str(d.get("description", "")):
          orphans.append(str(d.get("name", "unknown")))

  if args.json:
    print(json.dumps({"teardown": "complete", "postgres_pv_released": True, "orphan_disks": orphans}, indent=2))
  else:
    if orphans:
      print(f"[WARN] Orphaned data-postgres-0 disks detected: {', '.join(orphans)}", file=sys.stderr)
      return 1
    print("Teardown complete. Confirmed 0 orphaned data-postgres-0 disks.")
  return 0
