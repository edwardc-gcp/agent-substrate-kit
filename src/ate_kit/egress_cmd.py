"""`ate-kit egress`: safe live EgressPolicy inspection and read-modify-write updates.

Handles Agent Substrate v1.1.0 live EgressPolicy rules cleanly:
1. `kubectl ate get egress-policy` exits 0 even when an actor has no policy yet.
2. `kubectl ate update egress-policy` requires preserving `metadata.uid` and
   `metadata.version` (optimistic concurrency) and waiting up to 15s for DNS
   relay (5s) + egress gateway (10s) cache convergence.
3. Supports static `ate-secret://` credential injection (`allow`), per-Actor
   OIDC JWT injection (`allow-jwt`), and RFC 8693 Google Cloud Workload Identity
   Federation STS token exchange (`allow-wif`).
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


def _parse_replace_header(spec: str) -> Dict[str, Any]:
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
  entry: Dict[str, Any] = {"header": header, "credentialUri": uri}
  if prefix:
    entry["prefix"] = prefix
  return entry


def _build_rule(
    scheme: str, host: str, ports: List[int], replace_headers: List[Dict[str, Any]]
) -> Dict[str, Any]:
  block: Dict[str, Any] = {
      "hostnames": [host],
      "ports": {"numbers": sorted(set(ports))},
  }
  if replace_headers:
    block["effects"] = {"replaceHeaders": replace_headers}
  return {scheme: block}


def _normalize_proto_obj(obj: Any) -> Any:
  """Normalize protojson stringified int64 fields (e.g. expirationSeconds: '300' vs 300)."""
  if isinstance(obj, dict):
    out = {}
    for k, v in obj.items():
      if k == "expirationSeconds" and isinstance(v, (int, str)) and str(v).isdigit():
        out[k] = int(v)
      else:
        out[k] = _normalize_proto_obj(v)
    return out
  if isinstance(obj, list):
    return [_normalize_proto_obj(x) for x in obj]
  return obj


def _rule_target_key(rule: Dict[str, Any]) -> Tuple[Any, ...]:
  scheme = "https" if "https" in rule else ("http" if "http" in rule else "other")
  block = rule.get(scheme) or {}
  if not isinstance(block, dict):
    return (scheme, json.dumps(rule, sort_keys=True))
  hosts = tuple(sorted(block.get("hostnames") or []))
  ports = tuple(sorted(int(p) for p in ((block.get("ports") or {}).get("numbers") or [])))
  return (scheme, hosts, ports)


def _rule_signature(rule: Dict[str, Any]) -> Tuple[Any, ...]:
  scheme, hosts, ports = _rule_target_key(rule)[:3] if len(_rule_target_key(rule)) == 3 else ("other", (), ())
  block = rule.get(scheme) or {}
  if not isinstance(block, dict):
    return (scheme, json.dumps(rule, sort_keys=True))
  rh = ((block.get("effects") or {}).get("replaceHeaders")) or []
  rh_sig = tuple(sorted(
      json.dumps(_normalize_proto_obj(x), sort_keys=True) for x in rh if isinstance(x, dict)
  ))
  return (scheme, hosts, ports, rh_sig)


def _apply_egress_rule(
    *,
    actor: str,
    atespace: str,
    new_rule: Dict[str, Any],
    host: str,
    ports: List[int],
    scheme: str,
    token_file: Optional[str],
    dry_run: bool,
    wait: bool,
    wait_seconds: int,
    as_json: bool,
    label: str = "",
) -> int:
  existing, err = _fetch_policy(actor, atespace, token_file)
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
    new_target = _rule_target_key(new_rule)
    if any(_rule_signature(r) == new_sig for r in rules if isinstance(r, dict)):
      already_present = True
      payload = existing
    else:
      replaced = False
      for idx, r in enumerate(rules):
        if isinstance(r, dict) and _rule_target_key(r) == new_target:
          rules[idx] = new_rule
          replaced = True
          break
      if not replaced:
        rules.append(new_rule)
      payload = dict(existing)
      payload["rules"] = rules

  if dry_run:
    out = {
        "dry_run": True,
        "action": "noop" if already_present else action,
        "actor": actor,
        "atespace": atespace,
        "payload": payload,
    }
    if as_json:
      print(json.dumps(out, indent=2))
    else:
      print(f"Dry-run ({out['action']}) EgressPolicy for {atespace}/{actor}:")
      print(json.dumps(payload, indent=2))
    return 0

  if not already_present:
    res = run_cmd(
        ate_cmd([action, "egress-policy", actor, "-a", atespace, "-f", "-"], token_file=token_file),
        input_text=json.dumps(payload),
        timeout=60,
    )
    if res.rc != 0:
      err_txt = strip_default_identity_warning(res.stderr) or res.stdout.strip()
      print(f"[ERROR] `kubectl ate {action} egress-policy` failed: {err_txt}", file=sys.stderr)
      return 1

    if wait:
      if not as_json:
        print(f"Waiting {wait_seconds}s for DNS relay (5s) and egress gateway (10s) cache convergence...")
      time.sleep(wait_seconds)

  summary = {
      "actor": actor,
      "atespace": atespace,
      "action": "unchanged" if already_present else action,
      "scheme": scheme,
      "host": host,
      "ports": sorted(set(ports)),
      "rules_count": len(payload.get("rules") or []),
      "waited_seconds": wait_seconds if (wait and not already_present) else 0,
  }
  if label:
    summary["injection"] = label
  if as_json:
    print(json.dumps(summary, indent=2))
  else:
    extra = f" [{label}]" if label else ""
    print(
        f"EgressPolicy {summary['action']} for {atespace}/{actor}: "
        f"allowed {scheme}://{summary['host']}:{summary['ports']}{extra} "
        f"(total rules={summary['rules_count']})."
    )
  return 0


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
      scheme = "https" if "https" in r else ("http" if "http" in r else "other")
      block = r.get(scheme) or {}
      hosts = ", ".join(block.get("hostnames") or [])
      ports = (block.get("ports") or {}).get("numbers") or []
      rh = ((block.get("effects") or {}).get("replaceHeaders")) or []
      modes = []
      for x in rh:
        if not isinstance(x, dict):
          continue
        h = x.get("header", "")
        if "actorJwt" in x:
          modes.append(f"{h}:actorJwt")
        elif "tokenExchange" in x:
          modes.append(f"{h}:tokenExchange")
        elif "credentialUri" in x:
          modes.append(f"{h}:credentialUri")
        else:
          modes.append(h)
      suffix = f" [inject: {', '.join(modes)}]" if modes else ""
      print(f"  {idx}. {scheme}://{hosts} ports={ports}{suffix}")
  return 0


def run_egress_allow(args) -> int:
  try:
    replace_headers = [_parse_replace_header(s) for s in (args.replace_header or [])]
  except ValueError as exc:
    print(f"[ERROR] {exc}", file=sys.stderr)
    return 2

  scheme = "http" if getattr(args, "http", False) else "https"
  default_port = 80 if scheme == "http" else 443
  ports = args.port or [default_port]
  host = args.host.strip()
  new_rule = _build_rule(scheme, host, ports, replace_headers)
  return _apply_egress_rule(
      actor=args.actor,
      atespace=args.atespace,
      new_rule=new_rule,
      host=host,
      ports=ports,
      scheme=scheme,
      token_file=args.token_file,
      dry_run=args.dry_run,
      wait=args.wait,
      wait_seconds=args.wait_seconds,
      as_json=args.json,
  )


def run_egress_allow_jwt(args) -> int:
  if not (300 <= args.expiration <= 3600):
    print("[ERROR] --expiration must be between 300 and 3600 seconds (Agent Substrate API contract).", file=sys.stderr)
    return 2
  audiences = [a.strip() for a in (args.audience or []) if a.strip()]
  if not audiences:
    print("[ERROR] At least one --audience is required for `egress allow-jwt`.", file=sys.stderr)
    return 2

  scheme = "http" if args.http else "https"
  default_port = 80 if scheme == "http" else 443
  ports = args.port or [default_port]
  host = args.host.strip()
  rh_entry: Dict[str, Any] = {
      "header": args.header.strip(),
      "actorJwt": {
          "audiences": audiences,
          "expirationSeconds": args.expiration,
      },
  }
  if args.prefix:
    rh_entry["prefix"] = args.prefix

  new_rule = _build_rule(scheme, host, ports, [rh_entry])
  return _apply_egress_rule(
      actor=args.actor,
      atespace=args.atespace,
      new_rule=new_rule,
      host=host,
      ports=ports,
      scheme=scheme,
      token_file=args.token_file,
      dry_run=args.dry_run,
      wait=args.wait,
      wait_seconds=args.wait_seconds,
      as_json=args.json,
      label=f"actorJwt aud={audiences[0]} exp={args.expiration}s",
  )


def run_egress_allow_wif(args) -> int:
  if not (300 <= args.expiration <= 3600):
    print("[ERROR] --expiration must be between 300 and 3600 seconds (STS caps token at subject JWT expiry).", file=sys.stderr)
    return 2
  if not str(args.project_number).isdigit():
    print(f"[ERROR] --project-number must be numeric (got `{args.project_number}`).", file=sys.stderr)
    return 2

  provider_path = (
      f"iam.googleapis.com/projects/{args.project_number}/locations/global/"
      f"workloadIdentityPools/{args.pool}/providers/{args.provider}"
  )
  scopes = args.scope or ["https://www.googleapis.com/auth/cloud-platform"]
  ports = args.port or [443]
  host = args.host.strip()

  rh_entry: Dict[str, Any] = {
      "header": args.header.strip(),
      "prefix": args.prefix,
      "tokenExchange": {
          "tokenUrl": "https://sts.googleapis.com/v1/token",
          "subjectActorJwt": {
              "audiences": [f"https://{provider_path}"],
              "expirationSeconds": args.expiration,
          },
          "audiences": [f"//{provider_path}"],
          "scopes": scopes,
          "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
      },
  }
  new_rule = _build_rule("https", host, ports, [rh_entry])
  return _apply_egress_rule(
      actor=args.actor,
      atespace=args.atespace,
      new_rule=new_rule,
      host=host,
      ports=ports,
      scheme="https",
      token_file=args.token_file,
      dry_run=args.dry_run,
      wait=args.wait,
      wait_seconds=args.wait_seconds,
      as_json=args.json,
      label=f"WIF tokenExchange pool={args.pool}/{args.provider}",
  )
