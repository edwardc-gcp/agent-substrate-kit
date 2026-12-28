"""`ate-kit jwt`: inspect Actor JWT signing keys, export live OIDC JWKS, and plan zero-downtime rotation."""

import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from ate_kit.runner import (
    ate_cmd,
    kubectl_bin,
    parse_json_safe,
    run_cmd,
    strip_default_identity_warning,
)


def _parse_list_jwt_keys(raw: str) -> List[Dict[str, Any]]:
  """Parse `kubectl ate admin list-jwt-keys` tabular output into structured records."""
  keys: List[Dict[str, Any]] = []
  lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
  if not lines:
    return keys

  # Handle JSON if kubectl-ate ever outputs JSON
  parsed = parse_json_safe(raw)
  if isinstance(parsed, list):
    return [x for x in parsed if isinstance(x, dict)]
  if isinstance(parsed, dict) and isinstance(parsed.get("keys"), list):
    return [x for x in parsed["keys"] if isinstance(x, dict)]

  for ln in lines:
    parts = ln.split()
    if len(parts) < 2:
      continue
    first = parts[0].lower()
    if first in ("active", "kid", "id", "name", "key") or first.startswith(("---", "===")):
      continue
    # Common formats:
    #   <kid>  ES256  active   (or `* <kid> ES256`, or `<kid> ES256 true`)
    active = False
    if parts[0] in ("*", "->"):
      active = True
      parts = parts[1:]
    if len(parts) < 2:
      continue
    kid = parts[0]
    alg = parts[1]
    rest = " ".join(parts[2:]).lower()
    if any(tok in rest for tok in ("active", "signing", "true", "yes", "*")):
      active = True
    keys.append({"kid": kid, "alg": alg, "active": active, "raw": ln})
  return keys


def _pick_free_port() -> int:
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind(("127.0.0.1", 0))
    return int(s.getsockname()[1])


def _fetch_jwks_via_port_forward(
    namespace: str, service: str = "idp", timeout: float = 20.0
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
  """Fetch live OIDC JWKS from in-cluster ate-idp-server (`svc/idp:443/openid/v1/jwks`)."""
  port = _pick_free_port()
  pf_cmd = [kubectl_bin(), "-n", namespace, "port-forward", f"svc/{service}", f"{port}:443"]
  proc = subprocess.Popen(
      pf_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
  )
  try:
    deadline = time.time() + timeout
    last_err = "port-forward did not become ready"
    # ClusterTrustBundle CA verification: fetch the servicedns CA bundle if present
    ca_pem: Optional[str] = None
    ctb_res = run_cmd(
        [
            kubectl_bin(),
            "get",
            "clustertrustbundle",
            "-l",
            "podcert.ate.dev/canarying=live",
            "-o",
            "json",
        ],
        timeout=15,
    )
    if ctb_res.rc == 0:
      ctb_doc = parse_json_safe(ctb_res.stdout) or {}
      for item in ctb_doc.get("items") or []:
        spec = item.get("spec") or {}
        if spec.get("signerName") == "servicedns.podcert.ate.dev/identity" and spec.get("trustBundle"):
          ca_pem = str(spec["trustBundle"])
          break

    ctx = ssl.create_default_context()
    if ca_pem:
      ctx.load_verify_locations(cadata=ca_pem)
      # Connected over 127.0.0.1 port-forward; verify certificate chain against cluster CA
      ctx.check_hostname = False
    else:
      ctx.check_hostname = False
      ctx.verify_mode = ssl.CERT_NONE

    url = f"https://127.0.0.1:{port}/openid/v1/jwks"
    while time.time() < deadline:
      if proc.poll() is not None:
        _, serr = proc.communicate(timeout=2)
        return None, f"kubectl port-forward svc/{service} exited early: {serr.strip()}"
      try:
        req = urllib.request.Request(url, headers={"Host": f"{service}.{namespace}.svc"})
        with urllib.request.urlopen(req, timeout=3.0, context=ctx) as resp:
          body = resp.read().decode("utf-8", errors="replace")
          doc = parse_json_safe(body)
          if isinstance(doc, dict) and isinstance(doc.get("keys"), list):
            return doc, None
          last_err = f"Unexpected JWKS response: {body[:200]}"
      except Exception as exc:
        last_err = str(exc)
      time.sleep(0.4)
    return None, f"Timed out fetching {url}: {last_err}"
  finally:
    proc.terminate()
    try:
      proc.wait(timeout=3)
    except Exception:
      proc.kill()


def run_jwt_list(args) -> int:
  cmd = ate_cmd(
      ["admin", "list-jwt-keys", "--name", args.name, "--secret-namespace", args.namespace],
      token_file=args.token_file,
  )
  res = run_cmd(cmd, timeout=30)
  if res.rc != 0:
    err = strip_default_identity_warning(res.stderr) or res.stdout.strip()
    print(f"[ERROR] `kubectl ate admin list-jwt-keys` failed: {err}", file=sys.stderr)
    return 1

  keys = _parse_list_jwt_keys(res.stdout)
  if args.json:
    print(json.dumps({
        "secret": f"{args.namespace}/{args.name}",
        "count": len(keys),
        "keys": keys,
        "raw": res.stdout.strip(),
    }, indent=2))
    return 0

  print(f"Actor JWT signing pool ({args.namespace}/{args.name}): {len(keys)} key(s)")
  if keys:
    for k in keys:
      marker = " [ACTIVE]" if k.get("active") else " [published]"
      print(f"  - kid={k['kid']} alg={k['alg']}{marker}")
  else:
    print(res.stdout.strip())
  return 0


def run_jwt_jwks(args) -> int:
  if args.jwks_url:
    try:
      with urllib.request.urlopen(args.jwks_url, timeout=15.0) as resp:
        doc = parse_json_safe(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
      print(f"[ERROR] Failed to fetch JWKS from {args.jwks_url}: {exc}", file=sys.stderr)
      return 1
    if not isinstance(doc, dict) or not isinstance(doc.get("keys"), list):
      print(f"[ERROR] Response from {args.jwks_url} is not a valid JWKS object.", file=sys.stderr)
      return 1
  else:
    doc, err = _fetch_jwks_via_port_forward(args.namespace, service=args.service)
    if err or doc is None:
      print(f"[ERROR] {err}", file=sys.stderr)
      return 1

  payload = json.dumps(doc, indent=2) + "\n"
  if args.out:
    with open(args.out, "w", encoding="utf-8") as fh:
      fh.write(payload)
    os.chmod(args.out, 0o600)

  kids = [str(k.get("kid", "")) for k in doc.get("keys") or [] if isinstance(k, dict)]
  if args.json:
    print(json.dumps({
        "namespace": args.namespace,
        "key_count": len(kids),
        "kids": kids,
        "written_to": args.out,
        "jwks": doc,
    }, indent=2))
  else:
    print(f"Fetched live OIDC JWKS ({len(kids)} key(s)): {', '.join(kids)}")
    if args.out:
      print(f"Wrote JWKS JSON to {args.out} (mode 600).")
  return 0


def run_jwt_rotate_plan(args) -> int:
  pool_flags = f"--name {args.name} --secret-namespace {args.namespace}"
  alg_flag = f" --alg {args.alg}" if args.alg else ""
  steps = [
      {
          "step": 1,
          "title": "Record current active signing key",
          "command": f"kubectl ate admin list-jwt-keys {pool_flags}",
      },
      {
          "step": 2,
          "title": "Add standby key to pool (published in JWKS, not signing yet)",
          "command": f"kubectl ate admin add-jwt-key {pool_flags}{alg_flag}",
      },
      {
          "step": 3,
          "title": "Verify ate-idp-server publishes BOTH old and new kids in /openid/v1/jwks",
          "command": f"ate-kit jwt jwks --namespace {args.namespace} --out /tmp/ate-jwks.json",
      },
  ]
  if args.wif_pool and args.wif_provider:
    proj = f" --project={args.project}" if args.project else ""
    steps.append({
        "step": 4,
        "title": "Upload updated JWKS (containing both keys) to Google Cloud WIF provider BEFORE switching signer",
        "command": (
            f"gcloud iam workload-identity-pools providers update-oidc {args.wif_provider}"
            f"{proj} --location=global --workload-identity-pool={args.wif_pool}"
            " --jwk-json-path=/tmp/ate-jwks.json"
        ),
    })
  steps.append({
      "step": len(steps) + 1,
      "title": "Promote the new key to active signer (zero Actor restarts)",
      "command": f"kubectl ate admin activate-jwt-key {pool_flags} --key-id <NEW_KID>",
  })
  steps.append({
      "step": len(steps) + 1,
      "title": "Verify relying parties accept tokens signed by <NEW_KID> (wait out token TTL in prod: >=1h)",
      "command": "Verify pr-gate / Google Cloud STS accepts tokens with kid=<NEW_KID>",
  })
  steps.append({
      "step": len(steps) + 1,
      "title": "Remove retired key once all in-flight tokens have expired",
      "command": f"kubectl ate admin remove-jwt-key {pool_flags} --key-id <OLD_KID>",
  })
  if args.wif_pool and args.wif_provider:
    proj = f" --project={args.project}" if args.project else ""
    steps.append({
        "step": len(steps) + 1,
        "title": "Re-export and upload final JWKS (retired key removed) to Google Cloud WIF provider",
        "command": (
            f"ate-kit jwt jwks --namespace {args.namespace} --out /tmp/ate-jwks.json && "
            f"gcloud iam workload-identity-pools providers update-oidc {args.wif_provider}"
            f"{proj} --location=global --workload-identity-pool={args.wif_pool}"
            " --jwk-json-path=/tmp/ate-jwks.json"
        ),
    })

  emergency = (
      "Emergency compromised-key response: add-jwt-key -> activate-jwt-key immediately -> "
      "remove-jwt-key -> kubectl rollout restart deployment/atenet-egress -n "
      f"{args.namespace} (drops cached egress tokens)."
  )

  if args.json:
    print(json.dumps({
        "pool": f"{args.namespace}/{args.name}",
        "steps": steps,
        "emergency_runbook": emergency,
    }, indent=2))
    return 0

  print(f"Zero-Downtime Actor JWT Key Rotation Plan ({args.namespace}/{args.name})")
  print("=" * 72)
  for s in steps:
    print(f"  {s['step']}. {s['title']}")
    print(f"     $ {s['command']}")
  print("-" * 72)
  print(emergency)
  return 0
