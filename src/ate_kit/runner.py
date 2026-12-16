"""Subprocess helpers and manifest parsing utilities for `ate-kit`."""

from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

from ate_kit.assets import script_path


_DEFAULT_ID_WARN_RE = re.compile(
    r"^Warning:\s*no --token-file given;.*$", re.IGNORECASE | re.MULTILINE
)


@dataclass
class CmdResult:
  rc: int
  stdout: str
  stderr: str


def kubectl_bin() -> str:
  return os.environ.get("KUBECTL_BIN") or "kubectl"


def gcloud_bin() -> str:
  return os.environ.get("GCLOUD_BIN") or "gcloud"


def strip_default_identity_warning(stderr: str) -> str:
  lines = [
      ln for ln in stderr.splitlines()
      if not _DEFAULT_ID_WARN_RE.match(ln.strip())
  ]
  return "\n".join(lines).strip()


def run_cmd(
    cmd: List[str],
    *,
    input_text: Optional[str] = None,
    timeout: int = 120,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> CmdResult:
  proc = subprocess.run(
      cmd,
      input=input_text,
      capture_output=True,
      text=True,
      timeout=timeout,
      cwd=cwd,
      env=env,
      check=False,
  )
  return CmdResult(rc=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def ate_cmd(
    subargs: List[str],
    *,
    token_file: Optional[str] = None,
    trace: bool = False,
) -> List[str]:
  cmd = [kubectl_bin(), "ate"]
  if token_file:
    cmd.extend(["--token-file", token_file])
  if trace:
    cmd.append("--trace")
  cmd.extend(subargs)
  return cmd


def parse_json_safe(raw: str) -> Optional[Any]:
  text = raw.strip()
  if not text:
    return None
  try:
    return json.loads(text)
  except json.JSONDecodeError:
    return None


def _load_validator_module():
  vpath = script_path("ate_validate.py")
  spec = importlib.util.spec_from_file_location("_ate_validate_mod", vpath)
  if spec is None or spec.loader is None:
    raise RuntimeError(f"Unable to load validator module from {vpath}")
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def parse_manifest_file(path: Path) -> List[Dict[str, Any]]:
  """Parse a JSON or YAML manifest file into list of dicts using pure stdlib."""
  raw = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
  stripped = raw.lstrip()
  if not stripped:
    return []
  if path.suffix.lower() == ".json" or stripped.startswith(("{", "[")):
    parsed = json.loads(stripped)
    if isinstance(parsed, list):
      return [d for d in parsed if isinstance(d, dict)]
    return [parsed] if isinstance(parsed, dict) else []

  mod = _load_validator_module()
  docs: List[Dict[str, Any]] = []
  for _, doc_lines in mod.split_yaml_docs(raw):
    logical = mod.preprocess_yaml_lines(doc_lines)
    if not logical:
      continue
    anchors: Dict[str, Any] = {}
    parse_errors: List[Tuple[int, str]] = []
    parsed_doc, _ = mod.parse_yaml_block(
        logical, 0, logical[0][1], anchors, parse_errors=parse_errors
    )
    if parse_errors:
      raise ValueError(
          f"{path}:{parse_errors[0][0]}: {parse_errors[0][1]}"
      )
    if isinstance(parsed_doc, dict):
      docs.append(dict(parsed_doc))
    elif isinstance(parsed_doc, list):
      docs.extend(dict(d) for d in parsed_doc if isinstance(d, dict))
  return docs


def extract_volume_signature(
    doc: Dict[str, Any],
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, List[Tuple[str, str]]]]]:
  """Return canonical (volumes, container_mounts) signature for UpdateActor parity checks."""
  vols_raw = doc.get("volumes") or []
  vols: List[Tuple[str, str]] = []
  if isinstance(vols_raw, list):
    for v in vols_raw:
      if not isinstance(v, dict):
        continue
      vname = str(v.get("name", ""))
      vtype = "unknown"
      for candidate in (
          "durableDir",
          "systemInfo",
          "external",
          "externalVolumeTemplate",
          "emptyDir",
      ):
        if candidate in v:
          vtype = candidate
          break
      vols.append((vname, vtype))
  vols.sort()

  containers_raw = doc.get("containers") or []
  cmounts: List[Tuple[str, List[Tuple[str, str]]]] = []
  if isinstance(containers_raw, list):
    for c in containers_raw:
      if not isinstance(c, dict):
        continue
      cname = str(c.get("name", ""))
      mounts: List[Tuple[str, str]] = []
      for vm in c.get("volumeMounts") or []:
        if isinstance(vm, dict):
          mounts.append((str(vm.get("name", "")), str(vm.get("mountPath", ""))))
      mounts.sort()
      cmounts.append((cname, mounts))
  cmounts.sort()
  return vols, cmounts


def compare_template_volumes(
    v1_doc: Dict[str, Any], v2_doc: Dict[str, Any]
) -> List[str]:
  """Compare volumes and volumeMounts between v1 and v2 ActorTemplates."""
  v1_vols, v1_mounts = extract_volume_signature(v1_doc)
  v2_vols, v2_mounts = extract_volume_signature(v2_doc)
  diffs: List[str] = []
  if v1_vols != v2_vols:
    diffs.append(
        f"volumes mismatch: current={v1_vols} vs target={v2_vols}"
    )
  if v1_mounts != v2_mounts:
    diffs.append(
        f"volumeMounts mismatch: current={v1_mounts} vs target={v2_mounts}"
    )
  return diffs


def run_validator_script(paths: List[str]) -> CmdResult:
  vpath = script_path("ate_validate.py")
  return run_cmd([sys.executable, "-B", str(vpath), *paths], timeout=60)
