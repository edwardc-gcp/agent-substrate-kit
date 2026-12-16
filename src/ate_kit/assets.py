"""Asset resolution for bundled skills, references, and scripts."""

from pathlib import Path


def bundle_root() -> Path:
  """Return directory containing `skills/`, `references/`, and `scripts/`."""
  pkg_dir = Path(__file__).resolve().parent
  bundled = pkg_dir / "_bundled"
  if (bundled / "skills").is_dir():
    return bundled
  # Editable / source checkout layout: <repo>/src/ate_kit/assets.py
  repo_root = pkg_dir.parent.parent
  if (repo_root / "skills").is_dir():
    return repo_root
  raise FileNotFoundError(
      f"Unable to locate bundled skills/scripts from {pkg_dir}"
  )


def skills_dir() -> Path:
  return bundle_root() / "skills"


def references_dir() -> Path:
  return bundle_root() / "references"


def script_path(name: str) -> Path:
  p = bundle_root() / "scripts" / name
  if not p.is_file():
    raise FileNotFoundError(f"Bundled script not found: {p}")
  return p
