"""`ate-kit access`: OpenFGA AccessPolicy binding and scoped JWT token minting."""

import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple

from ate_kit.runner import (
    ate_cmd,
    kubectl_bin,
    parse_json_safe,
    run_cmd,
    strip_default_identity_warning,
)


VALID_ROLES = ("viewer", "editor", "owner")
ATE_TOKEN_AUDIENCE = "api.ate-system.svc"


def _parse_sa(sa_spec: str, default_ns: str) -> Tuple[str, str]:
  if ":" in sa_spec:
    ns, name = sa_spec.split(":", 1)
    ns, name = ns.strip(), name.strip()
  else:
    ns, name = default_ns, sa_spec.strip()
  if not ns or not name:
    raise ValueError(f"Invalid --sa `{sa_spec}`. Use `<namespace>:<service-account>` or `<service-account>`.")
  return ns, name


def _fetch_access_policy(
    atespace: str, token_file: Optional[str]
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
  res = run_cmd(
      ate_cmd(["get", "access-policy", "-a", atespace, "-o", "json"], token_file=token_file),
      timeout=30,
  )
  if res.rc != 0:
    err = strip_default_identity_warning(res.stderr) or res.stdout.strip()
    low = err.lower()
    if "not found" in low or "notfound" in low or "no access policy" in low:
      return None, None
    return None, f"Failed to query access-policy for {atespace}: {err}"
  if "no access policy" in res.stdout.lower():
    return None, None
  doc = parse_json_safe(res.stdout)
  if not isinstance(doc, dict) or not (doc.get("bindings") or (doc.get("metadata") or {}).get("uid")):
    return None, None
  return doc, None


def run_access_get(args) -> int:
  doc, err = _fetch_access_policy(args.atespace, args.token_file)
  if err:
    print(f"[ERROR] {err}", file=sys.stderr)
    return 1
  if doc is None:
    if args.json:
      print(json.dumps({"atespace": args.atespace, "exists": False, "bindings": []}, indent=2))
    else:
      print(f"Atespace `{args.atespace}` has no OpenFGA AccessPolicy configured.")
    return 0
  if args.json:
    print(json.dumps(doc, indent=2))
  else:
    print(f"AccessPolicy for atespace `{args.atespace}`:")
    for b in doc.get("bindings") or []:
      print(f"  - role={b.get('role')}: {', '.join(b.get('members') or [])}")
  return 0


def run_access_bind(args) -> int:
  if args.role not in VALID_ROLES:
    print(f"[ERROR] --role must be one of {', '.join(VALID_ROLES)} (got `{args.role}`).", file=sys.stderr)
    return 2

  try:
    sa_ns, sa_name = _parse_sa(args.sa, args.atespace)
  except ValueError as exc:
    print(f"[ERROR] {exc}", file=sys.stderr)
    return 2

  principal = f"user:system:serviceaccount:{sa_ns}:{sa_name}"
  existing, err = _fetch_access_policy(args.atespace, args.token_file)
  if err:
    print(f"[ERROR] {err}", file=sys.stderr)
    return 1

  action = "create"
  already_present = False
  if existing is None:
    payload: Dict[str, Any] = {
        "metadata": {"name": "default"},
        "bindings": [{"role": args.role, "members": [principal]}],
    }
  else:
    action = "update"
    payload = dict(existing)
    bindings: List[Dict[str, Any]] = [
        dict(b) for b in (existing.get("bindings") or []) if isinstance(b, dict)
    ]
    matched = None
    for b in bindings:
      if b.get("role") == args.role:
        matched = b
        break
    if matched is not None:
      members = list(matched.get("members") or [])
      if principal in members:
        already_present = True
      else:
        members.append(principal)
        matched["members"] = members
    else:
      bindings.append({"role": args.role, "members": [principal]})
    payload["bindings"] = bindings

  if args.dry_run:
    out = {
        "dry_run": True,
        "atespace": args.atespace,
        "create_sa": bool(args.create_sa),
        "service_account": f"{sa_ns}/{sa_name}",
        "principal": principal,
        "policy_action": "unchanged" if already_present else action,
        "token_out": args.token_out,
        "audience": ATE_TOKEN_AUDIENCE,
        "payload": payload,
    }
    if args.json:
      print(json.dumps(out, indent=2))
    else:
      print(f"Dry-run OpenFGA binding on `{args.atespace}`:")
      if args.create_sa:
        print(f"  1. Ensure ServiceAccount {sa_ns}/{sa_name} exists")
      print(f"  2. {out['policy_action']} AccessPolicy binding {principal} -> role={args.role}")
      if args.token_out:
        print(
            f"  3. Mint token (`--audience {ATE_TOKEN_AUDIENCE} --duration={args.duration}`) -> {args.token_out}"
        )
    return 0

  kbin = kubectl_bin()
  if args.create_sa:
    sa_manifest = json.dumps({
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": sa_name, "namespace": sa_ns},
    })
    res_sa = run_cmd([kbin, "apply", "-f", "-"], input_text=sa_manifest, timeout=30)
    if res_sa.rc != 0:
      print(f"[ERROR] Failed to create ServiceAccount {sa_ns}/{sa_name}: {res_sa.stderr.strip()}", file=sys.stderr)
      return 1

  if not already_present:
    res_pol = run_cmd(
        ate_cmd([action, "access-policy", "-a", args.atespace, "-f", "-"], token_file=args.token_file),
        input_text=json.dumps(payload),
        timeout=60,
    )
    if res_pol.rc != 0:
      err_txt = strip_default_identity_warning(res_pol.stderr) or res_pol.stdout.strip()
      print(f"[ERROR] `kubectl ate {action} access-policy` failed: {err_txt}", file=sys.stderr)
      return 1

  token_written: Optional[str] = None
  if args.token_out:
    res_tok = run_cmd(
        [
            kbin, "create", "token", sa_name, "-n", sa_ns,
            "--audience", ATE_TOKEN_AUDIENCE,
            f"--duration={args.duration}",
        ],
        timeout=30,
    )
    if res_tok.rc != 0:
      print(f"[ERROR] `kubectl create token` failed: {res_tok.stderr.strip()}", file=sys.stderr)
      return 1
    tpath = Path(args.token_out)
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(res_tok.stdout.strip() + "\n", encoding="utf-8")
    os.chmod(tpath, 0o600)
    token_written = str(tpath)

  summary = {
      "atespace": args.atespace,
      "principal": principal,
      "role": args.role,
      "policy_action": "unchanged" if already_present else action,
      "token_file": token_written,
      "audience": ATE_TOKEN_AUDIENCE if token_written else None,
  }
  if args.json:
    print(json.dumps(summary, indent=2))
  else:
    print(f"OpenFGA AccessPolicy {summary['policy_action']} on `{args.atespace}`: {principal} -> {args.role}")
    if token_written:
      print(f"  Scoped token written to {token_written} (audience={ATE_TOKEN_AUDIENCE}, chmod 600)")
      print(f"  Test with: kubectl ate --token-file {token_written} get actors -a {args.atespace}")
  return 0
