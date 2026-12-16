"""`ate-kit upgrade`: capacity-safe ActorTemplate v1 -> v2 upgrade state machine."""

import datetime
import json
from pathlib import Path
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from ate_kit.runner import (
    ate_cmd,
    compare_template_volumes,
    parse_json_safe,
    parse_manifest_file,
    run_cmd,
    run_validator_script,
    strip_default_identity_warning,
)


_TRACE_RE = re.compile(r"Trace ID:\s*([0-9a-fA-F]+)")


def _default_tag_name(actor: str) -> str:
  ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
  return f"pre-upgrade-{actor}-{ts}"


def _err_msg(res) -> str:
  err = strip_default_identity_warning(res.stderr)
  return err or res.stdout.strip() or f"exit code {res.rc}"


def _wait_golden_snapshot(
    tmpl: str,
    atespace: str,
    token_file: Optional[str],
    timeout_s: int,
    poll_s: float = 3.0,
) -> Tuple[Optional[str], Optional[str]]:
  deadline = time.monotonic() + timeout_s
  while True:
    res = run_cmd(
        ate_cmd(
            ["get", "actor-template", tmpl, "-a", atespace, "-o", "json"],
            token_file=token_file,
        ),
        timeout=30,
    )
    if res.rc == 0:
      doc = parse_json_safe(res.stdout) or {}
      gs = (doc.get("status") or {}).get("goldenSnapshotStatus") or {}
      g_err = gs.get("error") or gs.get("errorMessage")
      if g_err:
        return None, f"Golden Snapshot failed for {tmpl}: {g_err}"
      gtag = (gs.get("goldenTag") or {}).get("name")
      if gtag:
        return str(gtag), None
    if time.monotonic() >= deadline:
      return None, f"Timed out after {timeout_s}s waiting for Golden Snapshot on {tmpl}"
    time.sleep(poll_s)


def run_upgrade(args) -> int:
  actor = args.actor
  atespace = args.atespace
  target_tmpl = args.to_template
  token_file = args.token_file
  rollback_tag = args.tag or _default_tag_name(actor)

  # 1. Inspect current Actor state
  res_actor = run_cmd(
      ate_cmd(["get", "actor", actor, "-a", atespace, "-o", "json"], token_file=token_file),
      timeout=30,
  )
  if res_actor.rc != 0:
    print(f"[ERROR] Failed to inspect actor {atespace}/{actor}: {_err_msg(res_actor)}", file=sys.stderr)
    return 1
  actor_doc = parse_json_safe(res_actor.stdout) or {}
  cur_state = ((actor_doc.get("status") or {}).get("state")) or "UNKNOWN"
  cur_tmpl = ((actor_doc.get("actorTemplate") or {}).get("name")) or ""

  if cur_state == "ACTOR_STATE_CRASHED":
    print(
        f"[ERROR] Actor {atespace}/{actor} is ACTOR_STATE_CRASHED. "
        f"Run `kubectl ate revert actor {actor} -a {atespace}` before upgrading.",
        file=sys.stderr,
    )
    return 1

  # 2. Fetch current ActorTemplate for volume parity check
  v1_doc: Optional[Dict[str, Any]] = None
  if cur_tmpl:
    res_v1 = run_cmd(
        ate_cmd(["get", "actor-template", cur_tmpl, "-a", atespace, "-o", "json"], token_file=token_file),
        timeout=30,
    )
    if res_v1.rc == 0:
      v1_doc = parse_json_safe(res_v1.stdout)

  # 3. Validate --template-file (and check volume/mount parity BEFORE mutating anything)
  v2_doc: Optional[Dict[str, Any]] = None
  if args.template_file:
    tpath = Path(args.template_file)
    if not tpath.is_file():
      print(f"[ERROR] Template file not found: {tpath}", file=sys.stderr)
      return 1
    vres = run_validator_script([str(tpath)])
    if vres.rc != 0:
      print(f"[ERROR] Static validation failed for {tpath}:\n{vres.stdout}{vres.stderr}", file=sys.stderr)
      return 1
    try:
      parsed_docs = parse_manifest_file(tpath)
    except Exception as exc:
      print(f"[ERROR] Could not parse {tpath}: {exc}", file=sys.stderr)
      return 1
    if not parsed_docs:
      print(f"[ERROR] No manifest document found in {tpath}", file=sys.stderr)
      return 1
    v2_doc = parsed_docs[0]
    manifest_name = ((v2_doc.get("metadata") or {}).get("name")) or ""
    if manifest_name and manifest_name != target_tmpl:
      print(
          f"[ERROR] --to-template ({target_tmpl}) does not match metadata.name ({manifest_name}) in {tpath}.",
          file=sys.stderr,
      )
      return 1
  else:
    res_v2 = run_cmd(
        ate_cmd(["get", "actor-template", target_tmpl, "-a", atespace, "-o", "json"], token_file=token_file),
        timeout=30,
    )
    if res_v2.rc == 0:
      v2_doc = parse_json_safe(res_v2.stdout)
    else:
      print(
          f"[ERROR] Target template {atespace}/{target_tmpl} does not exist. "
          "Pass --template-file <v2.yaml> to register it safely.",
          file=sys.stderr,
      )
      return 1

  if v1_doc and v2_doc:
    vol_diffs = compare_template_volumes(v1_doc, v2_doc)
    if vol_diffs:
      print(
          "[ERROR] UpdateActor requires identical volumes and volumeMounts between "
          f"{cur_tmpl} and {target_tmpl}:\n  - " + "\n  - ".join(vol_diffs),
          file=sys.stderr,
      )
      return 1

  # Check if target template already exists
  res_v2_exists = run_cmd(
      ate_cmd(["get", "actor-template", target_tmpl, "-a", atespace, "-o", "json"], token_file=token_file),
      timeout=30,
  )
  v2_exists = res_v2_exists.rc == 0

  plan: List[str] = []
  if cur_state == "ACTOR_STATE_RUNNING":
    plan.append(
        f"1. Suspend {atespace}/{actor} synchronously (`--mode=sync`) to flush durableDir and free Worker slot"
    )
  else:
    plan.append(f"1. Actor {atespace}/{actor} is already {cur_state} (no suspend needed)")
  if not args.skip_tag:
    plan.append(f"2. Create rollback Tag `{rollback_tag}` from {atespace}/{actor}")
  if not v2_exists and args.template_file:
    plan.append(f"3. Create ActorTemplate `{target_tmpl}` from {args.template_file} and wait for Golden Snapshot")
  else:
    plan.append(f"3. Verify Golden Snapshot is Ready on `{target_tmpl}`")
  plan.append(f"4. Update {atespace}/{actor} template: `{cur_tmpl or 'unknown'}` -> `{target_tmpl}`")
  if not args.no_resume:
    plan.append(f"5. Resume {atespace}/{actor} with `--trace` (expected SNAPSHOT_FIDELITY_VOLUMES fallback)")

  if args.dry_run:
    result = {
        "dry_run": True,
        "actor": actor,
        "atespace": atespace,
        "from_template": cur_tmpl,
        "to_template": target_tmpl,
        "rollback_tag": None if args.skip_tag else rollback_tag,
        "volume_parity": "ok",
        "plan": plan,
    }
    if args.json:
      print(json.dumps(result, indent=2))
    else:
      print(f"Dry-run upgrade plan for {atespace}/{actor} ({cur_tmpl} -> {target_tmpl}):")
      for step in plan:
        print(f"  {step}")
    return 0

  # Execute capacity-safe upgrade sequence:
  # ALWAYS suspend & tag BEFORE creating/waiting for v2 Golden Snapshot so
  # single-slot WorkerPools never deadlock waiting for a Worker slot.
  if cur_state == "ACTOR_STATE_RUNNING":
    res = run_cmd(
        ate_cmd(["suspend", "actor", actor, "-a", atespace, "--mode=sync"], token_file=token_file),
        timeout=120,
    )
    if res.rc != 0:
      print(f"[ERROR] SuspendActor failed: {_err_msg(res)}", file=sys.stderr)
      return 1

  created_tag: Optional[str] = None
  if not args.skip_tag:
    res = run_cmd(
        ate_cmd(["create", "tag", rollback_tag, "-a", atespace, "--actor", actor], token_file=token_file),
        timeout=60,
    )
    if res.rc != 0:
      err = _err_msg(res)
      if "AlreadyExists" not in err and "already exists" not in err.lower():
        print(f"[ERROR] CreateTag `{rollback_tag}` failed: {err}", file=sys.stderr)
        return 1
    created_tag = rollback_tag

  if not v2_exists and args.template_file:
    res = run_cmd(
        ate_cmd(["create", "actor-template", "-f", args.template_file], token_file=token_file),
        timeout=60,
    )
    if res.rc != 0:
      print(f"[ERROR] CreateActorTemplate failed: {_err_msg(res)}", file=sys.stderr)
      return 1

  golden_tag, g_err = _wait_golden_snapshot(
      target_tmpl, atespace, token_file, timeout_s=args.wait_timeout
  )
  if g_err:
    print(f"[ERROR] {g_err}", file=sys.stderr)
    return 1

  res_upd = run_cmd(
      ate_cmd(["update", "actor", actor, f"--template={target_tmpl}", "-a", atespace], token_file=token_file),
      timeout=60,
  )
  if res_upd.rc != 0:
    print(f"[ERROR] UpdateActor failed: {_err_msg(res_upd)}", file=sys.stderr)
    return 1

  trace_id: Optional[str] = None
  final_state = "ACTOR_STATE_SUSPENDED"
  worker_pod = ""
  if not args.no_resume:
    res_res = run_cmd(
        ate_cmd(["resume", "actor", actor, "-a", atespace], token_file=token_file, trace=True),
        timeout=120,
    )
    if res_res.rc != 0:
      print(f"[ERROR] ResumeActor failed: {_err_msg(res_res)}", file=sys.stderr)
      return 1
    m = _TRACE_RE.search(res_res.stdout + "\n" + res_res.stderr)
    if m:
      trace_id = m.group(1)

    res_post = run_cmd(
        ate_cmd(["get", "actor", actor, "-a", atespace, "-o", "json"], token_file=token_file),
        timeout=30,
    )
    if res_post.rc == 0:
      post_doc = parse_json_safe(res_post.stdout) or {}
      st = post_doc.get("status") or {}
      final_state = st.get("state") or final_state
      worker_pod = (st.get("workerAssignment") or {}).get("workerPod") or ""

  summary = {
      "actor": actor,
      "atespace": atespace,
      "from_template": cur_tmpl,
      "to_template": target_tmpl,
      "rollback_tag": created_tag,
      "golden_tag": golden_tag,
      "state": final_state,
      "worker_pod": worker_pod,
      "trace_id": trace_id,
      "expected_fidelity": "SNAPSHOT_FIDELITY_VOLUMES",
  }
  if args.json:
    print(json.dumps(summary, indent=2))
  else:
    print(f"Upgraded {atespace}/{actor}: {cur_tmpl} -> {target_tmpl}")
    print(f"  Rollback Tag   : {created_tag or '(skipped)'}")
    print(f"  Golden Tag     : {golden_tag}")
    print(f"  State          : {final_state} (workerPod={worker_pod or '<none>'})")
    if trace_id:
      print(f"  Resume Trace   : {trace_id}")
    print("  Fidelity       : SNAPSHOT_FIDELITY_VOLUMES (RAM reset, durableDir preserved)")
  return 0
