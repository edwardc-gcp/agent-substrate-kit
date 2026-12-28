"""`ate-kit setup`: install bundled skills into coding agents and verify CLI/cluster."""

from pathlib import Path
import shutil
import sys
from typing import List, Tuple

from ate_kit import __version__
from ate_kit.assets import references_dir, skills_dir
from ate_kit.runner import kubectl_bin, run_cmd


SKILL_NAMES = ("substrate-workflow", "substrate-adopt", "substrate-ops", "substrate-perf", "substrate-fleet")


def _target_skill_roots(workspace: bool, home: Path, cwd: Path) -> List[Tuple[str, Path]]:
  if workspace:
    return [
        ("Antigravity / Gemini workspace", cwd / ".gemini" / "skills"),
        ("Claude Code workspace", cwd / ".claude" / "skills"),
        ("Codex / Agent Skills workspace", cwd / ".agents" / "skills"),
    ]

  targets: List[Tuple[str, Path]] = []
  # Always install to ~/.gemini/config/skills (Antigravity/Jetski global skills)
  # and ~/.agents/skills (cross-agent standard). Also install into detected
  # Claude Code / Codex directories if present.
  targets.append(("Antigravity / Gemini", home / ".gemini" / "config" / "skills"))
  targets.append(("Cross-agent (.agents)", home / ".agents" / "skills"))
  if (home / ".claude").exists():
    targets.append(("Claude Code", home / ".claude" / "skills"))
  if (home / ".codex").exists():
    targets.append(("Codex", home / ".codex" / "skills"))
  return targets


def _install_skill_dir(src_skill: Path, refs_src: Path, dst_skill: Path, dry_run: bool) -> None:
  if dry_run:
    return
  if dst_skill.exists():
    shutil.rmtree(dst_skill)
  dst_skill.mkdir(parents=True, exist_ok=True)

  # Copy SKILL.md and rewrite ../../references/ -> references/ so every installed
  # copy has self-contained, valid relative links regardless of install location.
  skill_md = (src_skill / "SKILL.md").read_text(encoding="utf-8")
  skill_md = skill_md.replace("../../references/", "references/")
  (dst_skill / "SKILL.md").write_text(skill_md, encoding="utf-8")

  dst_refs = dst_skill / "references"
  if refs_src.is_dir():
    shutil.copytree(refs_src, dst_refs)


def _check_tool_status() -> List[str]:
  lines: List[str] = []
  kbin = kubectl_bin()
  kpath = shutil.which(kbin)
  if kpath:
    ctx = run_cmd([kbin, "config", "current-context"], timeout=10)
    ctx_name = ctx.stdout.strip() if ctx.rc == 0 else "(no active context)"
    lines.append(f"  kubectl     : OK ({kpath}, context={ctx_name})")
    ate = run_cmd([kbin, "ate", "--version"], timeout=10)
    if ate.rc == 0 and ate.stdout.strip():
      ver_line = ate.stdout.strip().splitlines()[0]
      lines.append(f"  kubectl-ate : OK ({ver_line})")
    else:
      lines.append(
          "  kubectl-ate : MISSING (install from https://github.com/agent-substrate/substrate/releases)"
      )
  else:
    lines.append("  kubectl     : MISSING (install kubectl and kubectl-ate)")

  ate_kit_path = shutil.which("ate-kit")
  if ate_kit_path:
    lines.append(f"  ate-kit     : OK ({ate_kit_path}, v{__version__})")
  else:
    lines.append(
        f"  ate-kit     : running ephemeral v{__version__} "
        "(tip: run `uv tool install git+https://github.com/edwardc-gcp/agent-substrate-kit.git`)"
    )
  return lines


def run_setup(args) -> int:
  home = Path(args.home).expanduser() if getattr(args, "home", None) else Path.home()
  cwd = Path.cwd()
  src_skills = skills_dir()
  src_refs = references_dir()
  targets = _target_skill_roots(args.workspace, home, cwd)

  mode = "DRY-RUN" if args.dry_run else "INSTALL"
  print(f"Agent Substrate Kit (ate-kit v{__version__}) setup [{mode}]")
  print("")
  print("Environment checks:")
  for line in _check_tool_status():
    print(line)
  print("")

  primary_workflow_path: Path = targets[0][1] / "substrate-workflow" / "SKILL.md"
  print("Skill installation targets:")
  for label, root in targets:
    action = "would install" if args.dry_run else "installed"
    print(f"  - {label}: {root} ({action} {', '.join(SKILL_NAMES)})")
    for sname in SKILL_NAMES:
      src = src_skills / sname
      if not (src / "SKILL.md").is_file():
        print(f"ERROR: missing bundled skill {src}", file=sys.stderr)
        return 1
      _install_skill_dir(src, src_refs, root / sname, dry_run=args.dry_run)

  print("")
  if args.dry_run:
    print("Dry-run complete. Re-run without --dry-run to install skills.")
  else:
    print("Setup complete. Read the workflow skill below to begin:")
  # Contract with setup.md: last line is ALWAYS the workflow SKILL.md path.
  print(str(primary_workflow_path))
  return 0
