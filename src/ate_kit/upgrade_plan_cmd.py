"""`ate-kit upgrade-plan`: live Version Skew audit & 4-phase rolling upgrade readiness check."""

import json
import re
import sys
from typing import Any, Dict, List, Optional

from ate_kit.runner import (
    ate_cmd,
    kubectl_bin,
    parse_json_safe,
    run_cmd,
    strip_default_identity_warning,
)


_TAG_RE = re.compile(r":([^:@/]+)(?:@sha256:[a-f0-9]+)?$")
_PREVIEW_RE = re.compile(r"^--preview=(.+)$")


def _extract_tag(image: str) -> str:
  m = _TAG_RE.search(image or "")
  return m.group(1) if m else "unknown"


def _inspect_deployment_images(namespace: str, name: str) -> Dict[str, Any]:
  res = run_cmd([kubectl_bin(), "-n", namespace, "get", "deploy", name, "-o", "json"], timeout=20)
  if res.rc != 0:
    return {"present": False, "namespace": namespace, "name": name}
  doc = parse_json_safe(res.stdout) or {}
  spec = doc.get("spec") or {}
  status = doc.get("status") or {}
  containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
  images = [str(c.get("image", "")) for c in containers if isinstance(c, dict)]
  preview_gates: List[str] = []
  for c in containers:
    if not isinstance(c, dict):
      continue
    for arg in (c.get("args") or []) + (c.get("command") or []):
      m = _PREVIEW_RE.match(str(arg))
      if m:
        preview_gates.extend(g.strip() for g in m.group(1).split(",") if g.strip())
    for ev in c.get("env") or []:
      if isinstance(ev, dict) and ev.get("name") == "ATE_PREVIEW" and ev.get("value"):
        preview_gates.extend(g.strip() for g in str(ev["value"]).split(",") if g.strip())

  return {
      "present": True,
      "namespace": namespace,
      "name": name,
      "image": images[0] if images else "",
      "tag": _extract_tag(images[0]) if images else "unknown",
      "ready": int(status.get("readyReplicas") or 0),
      "desired": int(spec.get("replicas") or 0),
      "paused": bool(spec.get("paused", False)),
      "preview_gates": sorted(set(preview_gates)),
  }


def _inspect_daemonset(namespace: str, name: str) -> Dict[str, Any]:
  res = run_cmd([kubectl_bin(), "-n", namespace, "get", "ds", name, "-o", "json"], timeout=20)
  if res.rc != 0:
    return {"present": False, "namespace": namespace, "name": name}
  doc = parse_json_safe(res.stdout) or {}
  spec = doc.get("spec") or {}
  status = doc.get("status") or {}
  containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
  img = str(containers[0].get("image", "")) if containers and isinstance(containers[0], dict) else ""
  return {
      "present": True,
      "namespace": namespace,
      "name": name,
      "image": img,
      "tag": _extract_tag(img),
      "ready": int(status.get("numberReady") or 0),
      "desired": int(status.get("desiredNumberScheduled") or 0),
  }


def _inspect_workerpools() -> List[Dict[str, Any]]:
  res = run_cmd([kubectl_bin(), "get", "workerpools", "-A", "-o", "json"], timeout=20)
  if res.rc != 0:
    return []
  doc = parse_json_safe(res.stdout) or {}
  pools: List[Dict[str, Any]] = []
  for item in doc.get("items") or []:
    meta = item.get("metadata") or {}
    spec = item.get("spec") or {}
    ns = str(meta.get("namespace", "default"))
    name = str(meta.get("name", ""))
    img = str(spec.get("workerImage", ""))
    classes = [str(c.get("name", "")) for c in (spec.get("sandboxClasses") or []) if isinstance(c, dict)]
    dep = _inspect_deployment_images(ns, name)
    pools.append({
        "namespace": ns,
        "name": name,
        "sandbox_class": classes[0] if classes else "unknown",
        "worker_image": img,
        "tag": _extract_tag(img),
        "ready": dep.get("ready", 0),
        "desired": int(spec.get("replicas") or 0),
        "paused": dep.get("paused", False),
    })
  return pools


def _inspect_crashed_actors(token_file: Optional[str]) -> List[str]:
  res = run_cmd(ate_cmd(["get", "actors", "-A", "-o", "json"], token_file=token_file), timeout=20)
  if res.rc != 0:
    return []
  doc = parse_json_safe(res.stdout)
  items = doc if isinstance(doc, list) else ((doc or {}).get("items") if isinstance(doc, dict) else [])
  crashed: List[str] = []
  for item in items or []:
    if not isinstance(item, dict):
      continue
    st = str((item.get("status") or {}).get("state") or item.get("state") or "")
    if "CRASHED" in st.upper():
      meta = item.get("metadata") or {}
      crashed.append(f"{meta.get('atespace', '?')}/{meta.get('name', '?')}")
  return crashed


def run_upgrade_plan(args) -> int:
  ns = args.system_namespace
  pcc = _inspect_deployment_images("podcertificate-controller-system", "podcertificate-controller")
  atelet = _inspect_daemonset(ns, "atelet")
  pools = _inspect_workerpools()
  apiserver = _inspect_deployment_images(ns, "ate-api-server")
  idp = _inspect_deployment_images(ns, "ate-idp-server")
  controller = _inspect_deployment_images(ns, "ate-controller")
  router = _inspect_deployment_images(ns, "atenet-router")
  egress = _inspect_deployment_images(ns, "atenet-egress")
  crashed = _inspect_crashed_actors(args.token_file)

  preview_gates = sorted(set(
      (apiserver.get("preview_gates") or [])
      + (controller.get("preview_gates") or [])
      + (router.get("preview_gates") or [])
      + (egress.get("preview_gates") or [])
  ))
  warnings: List[str] = []
  if preview_gates:
    warnings.append(
        f"Active preview gate(s) detected ({', '.join(preview_gates)}): "
        "official Agent Substrate version-skew rollback guarantees are forfeited while preview gates are enabled."
    )
  paused_pools = [f"{p['namespace']}/{p['name']}" for p in pools if p.get("paused")]
  if paused_pools:
    warnings.append(
        f"Paused WorkerPool Deployment(s) detected ({', '.join(paused_pools)}): "
        "resume all paused pools before starting Step 4 (control-plane upgrade)."
    )
  if crashed:
    warnings.append(
        f"{len(crashed)} CRASHED Actor(s) detected ({', '.join(crashed[:5])}): "
        "revert or delete crashed actors before starting an upgrade."
    )

  # Collect distinct tags across core components
  tags = {
      "podcertificate-controller": pcc.get("tag", "missing"),
      "atelet": atelet.get("tag", "missing"),
      "ate-api-server": apiserver.get("tag", "missing"),
      "ate-idp-server": idp.get("tag", "missing"),
      "ate-controller": controller.get("tag", "missing"),
      "atenet-router": router.get("tag", "missing"),
      "atenet-egress": egress.get("tag", "missing"),
  }

  target = args.target_version or "<NEXT_RELEASE>"
  phases = [
      {
          "phase": "Step 1",
          "components": ["podcertificate-controller"],
          "impact": "None (~1 min)",
          "command": "go run ./cmd/ate-setup deploy podcertificate-controller --config ~/ate-upgrade/new.yaml",
      },
      {
          "phase": "Step 2",
          "components": ["atelet (DaemonSet, node by node)"],
          "impact": "Running actors unaffected (must finish before Step 3)",
          "command": "go run ./cmd/ate-setup deploy atelet --config ~/ate-upgrade/new.yaml --rollout-timeout 1h",
      },
      {
          "phase": "Step 3",
          "components": [f"WorkerPool/{p['namespace']}/{p['name']} ({p['sandbox_class']})" for p in pools] or ["All WorkerPools (spec.workerImage)"],
          "impact": "Running actors receive SIGTERM + 30m cooperative suspend window",
          "command": "kubectl -n <NS> patch workerpool <POOL> --type merge -p '{\"spec\":{\"workerImage\":\"<NEW_DIGEST>\"}}'",
      },
      {
          "phase": "Step 4a-4e",
          "components": [
              "4a: ate-api-server + ate-idp-server (DB schema migration — back up Postgres first!)",
              "4b: CRDs + ate-controller",
              "4c: atenet-router + atenet-egress",
              "4d: SandboxConfig",
              "4e: Remaining system bundle (--setup-csi=none) + kubectl-ate client",
          ],
          "impact": "Brief retriable API / connection reset; reverse order for rollback (Step 4 -> 3 -> 2 -> 1)",
          "command": "go run ./cmd/ate-setup deploy apiserver && ate-controller && atenet && sandboxconfig && ate-system --setup-csi=none",
      },
  ]

  report = {
      "target_version": target,
      "rollback_guaranteed": len(preview_gates) == 0,
      "preview_gates": preview_gates,
      "component_versions": tags,
      "workerpools": pools,
      "crashed_actors": crashed,
      "warnings": warnings,
      "upgrade_order": phases,
  }

  if args.json:
    print(json.dumps(report, indent=2))
    return 0

  print(f"Agent Substrate Control-Plane Upgrade & Version-Skew Audit (target: {target})")
  print("=" * 78)
  print("Current Component Inventory (strict upgrade order):")
  for idx, (comp, tag) in enumerate(tags.items(), 1):
    print(f"  {idx}. {comp:<28} tag={tag}")
  if pools:
    print(f"\nWorkerPools ({len(pools)}):")
    for p in pools:
      paused_s = " [PAUSED]" if p["paused"] else ""
      print(
          f"  - {p['namespace']}/{p['name']} ({p['sandbox_class']}): "
          f"tag={p['tag']} ready={p['ready']}/{p['desired']}{paused_s}"
      )
  print(f"\nPreview Gates       : {', '.join(preview_gates) if preview_gates else 'none (100% GA)'}")
  print(f"Rollback Guarantee  : {'YES (official 4-phase reverse rollback supported)' if not preview_gates else 'FORFEITED (preview gate active)'}")
  if warnings:
    print("\nWarnings:")
    for w in warnings:
      print(f"  [WARN] {w}")
  print("\nStrict 4-Phase Rolling Upgrade Sequence:")
  for ph in phases:
    print(f"  {ph['phase']}: {', '.join(ph['components'])}")
    print(f"    Impact : {ph['impact']}")
  return 0
