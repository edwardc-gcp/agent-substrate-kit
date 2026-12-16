"""`ate-kit egress`: safe live EgressPolicy inspection and read-modify-write updates.

Handles two live Agent Substrate v1.1.0 gotchas automatically:
1. `kubectl ate get egress-policy` exits 0 even when an actor has no policy yet.
2. `kubectl ate update egress-policy` requires preserving `metadata.uid` and
   `metadata.version` (optimistic concurrency) and waiting up to 15s for DNS
   relay (5s) + egress gateway (10s) cache convergence.
"""

import json
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from ate_kit.runner import (
    ate_cmd,
    parse_json_safe,
    run_cmd,
    strip_default_identity_warning,
)


def _fetch_policy(
    actor: str, atespace: str, token_file: Optional[str]
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
  res = run_cmd(
      ate_cmd(["get", "egress-policy", actor, "-a", atespace, "-o", "json"], token_file=token_file),
      timeout=30,
  )
  if res.rc != 0:
    err = strip_default_identity_warning(res.stderr) or res.stdout.strip()
    low = err.lower()
    if "not found" in low or "notfound" in low or "has no egress policy" in low:
      return None, None
    return None, f"Failed to query egress-policy for {atespace}/{actor}: {err}"

  if "has no egress policy" in res.stdout.lower():
    return None, None
  doc = parse_json_safe(res.stdout)
  if not isinstance(doc, dict) or not (doc.get("rules") or (doc.get("metadata") or {}).get("uid")):
    return None, None
  return doc, None


def _parse_replace_header(spec: str) -> Dict[str, str]:
  # Format: HeaderName:Prefix:ate-secret://...  (Prefix may be empty)
  parts = spec.split(":", 2)
  if len(parts) != 3 or not parts[0].strip() or not parts[2].strip():
    raise ValueError(
        f"Invalid --replace-header `{spec}`. Expected `Header:Prefix:ate-secret://...` "
        "(example: `Authorization:Bearer :ate-secret://k8s.io/default/agent-secrets/vertex-creds/token`)."
    )
  header, prefix, uri = parts[0].strip(), parts[1], parts[2].strip()
  if not uri.startswith("ate-secret://"):
    raise ValueError(f"--replace-header credentialUri must start with `ate-secret://` (got `{uri}`).")
  entry: Dict[str, str] = {"header": header, "credentialUri": uri}
  if prefix:
    entry["prefix"] = prefix
  return entry


def _build_https_rule(host: str, ports: List[int], replace_headers: List[Dict[str, str]]) -> Dict[str, Any]:
  https_block: Dict[str, Any] = {
      "hostnames": [host],
      "ports": {"numbers": sorted(set(ports))},
  }
  if replace_headers:
    https_block["effects"] = {"replaceHeaders": replace_headers}
  return {"https": https_block}


def _rule_signature(rule: Dict[str, Any]) -> Tuple[Any, ...]:
  https = rule.get("https") or {}
  hosts = tuple(sorted(https.get("hostnames") or []))
  ports = tuple(sorted((https.get("ports") or {}).get("numbers") or []))
  rh = ((https.get("effects") or {}).get("replaceHeaders")) or []
  rh_sig = tuple(sorted(
      (str(x.get("header", "")), str(x.get("prefix", "")), str(x.get("credentialUri", "")))
      for x in rh if isinstance(x, dict)
  ))
  return (hosts, ports, rh_sig)


def run_egress_list(args) -> int:
  doc, err = _fetch_policy(args.actor, args.atespace, args.token_file)
  if err:
    print(f"[ERROR] {err}", file=sys.stderr)
    return 1
  if doc is None:
    if args.json:
      print(json.dumps({"actor": args.actor, "atespace": args.atespace, "exists": False, "rules": []}, indent=2))
    else:
      print(f"Actor {args.atespace}/{args.actor} has no EgressPolicy (all outbound traffic blocked).")
    return 0

  if args.json:
    print(json.dumps(doc, indent=2))
  else:
    meta = doc.get("metadata") or {}
    rules = doc.get("rules") or []
    print(f"EgressPolicy for {args.atespace}/{args.actor} (version={meta.get('version', '?')}, rules={len(rules)}):")
    for idx, r in enumerate(rules, 1):
      https = r.get("https") or {}
      hosts = ", ".join(https.get("hostnames") or [])
      ports = (https.get("ports") or {}).get("numbers") or []
      rh = ((https.get("effects") or {}).get("replaceHeaders")) or []
      suffix = f" [inject: {', '.join(x.get('header', '') for x in rh)}]" if rh else ""
      print(f"  {idx}. https://{hosts} ports={ports}{suffix}")
  return 0


def run_egress_allow(args) -> int:
  try:
    replace_headers = [_parse_replace_header(s) for s in (args.replace_header or [])]
  except ValueError as exc:
    print(f"[ERROR] {exc}", file=sys.stderr)
    return 2

  ports = args.port or [443]
  new_rule = _build_https_rule(args.host.strip(), ports, replace_headers)

  existing, err = _fetch_policy(args.actor, args.atespace, args.token_file)
  if err:
    print(f"[ERROR] {err}", file=sys.stderr)
    return 1

  action = "create"
  already_present = False
  if existing is None:
    payload: Dict[str, Any] = {"rules": [new_rule]}
  else:
    action = "update"
    rules = list(existing.get("rules") or [])
    new_sig = _rule_signature(new_rule)
    if any(_rule_signature(r) == new_sig for r in rules if isinstance(r, dict)):
      already_present = True
      payload = existing
    else:
      rules.append(new_rule)
      payload = dict(existing)
      payload["rules"] = rules

  if args.dry_run:
    out = {
        "dry_run": True,
        "action": "noop" if already_present else action,
        "actor": args.actor,
        "atespace": args.atespace,
        "payload": payload,
    }
    if args.json:
      print(json.dumps(out, indent=2))
    else:
      print(f"Dry-run ({out['action']}) EgressPolicy for {args.atespace}/{args.actor}:")
      print(json.dumps(payload, indent=2))
    return 0

  if not already_present:
    res = run_cmd(
        ate_cmd([action, "egress-policy", args.actor, "-a", args.atespace, "-f", "-"], token_file=args.token_file),
        input_text=json.dumps(payload),
        timeout=60,
    )
    if res.rc != 0:
      err_txt = strip_default_identity_warning(res.stderr) or res.stdout.strip()
      print(f"[ERROR] `kubectl ate {action} egress-policy` failed: {err_txt}", file=sys.stderr)
      return 1

    if args.wait:
      if not args.json:
        print(f"Waiting {args.wait_seconds}s for DNS relay (5s) and egress gateway (10s) cache convergence...")
      time.sleep(args.wait_seconds)

  summary = {
      "actor": args.actor,
      "atespace": args.atespace,
      "action": "unchanged" if already_present else action,
      "host": args.host.strip(),
      "ports": sorted(set(ports)),
      "rules_count": len(payload.get("rules") or []),
      "waited_seconds": args.wait_seconds if (args.wait and not already_present) else 0,
  }
  if args.json:
    print(json.dumps(summary, indent=2))
  else:
    print(
        f"EgressPolicy {summary['action']} for {args.atespace}/{args.actor}: "
        f"allowed {summary['host']}:{summary['ports']} (total rules={summary['rules_count']})."
    )
  return 0
