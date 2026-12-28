#!/usr/bin/env bash
# Validates package metadata, plugin manifest, setup.md, skill frontmatter,
# relative links, rule token budget, bash 3.2 syntax, and Python compilation.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FAIL=0

pass() { echo "[PASS] $1"; }
fail() { echo "[FAIL] $1" >&2; FAIL=$((FAIL + 1)); }

# 1. Validate plugin.json schema
if python3 -B - "${ROOT}/plugin.json" <<'PYEOF'
import json, sys

ALLOWED_KEYS = {
    "name", "displayName", "version", "description", "category",
    "keywords", "logo", "suggestedPrompts", "author", "homepage",
    "repository", "disabled",
}

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)

unknown = sorted(set(data.keys()) - ALLOWED_KEYS)
if unknown:
    print(f"Unknown top-level keys in plugin.json: {unknown}", file=sys.stderr)
    sys.exit(1)

for req in ("name", "version", "description"):
    if not data.get(req):
        print(f"Missing required field `{req}` in plugin.json", file=sys.stderr)
        sys.exit(1)

prompts = data.get("suggestedPrompts", [])
if len(prompts) != 3 or any(not isinstance(p, str) or not p.strip() for p in prompts):
    print("plugin.json should define exactly 3 non-empty suggestedPrompts", file=sys.stderr)
    sys.exit(1)
PYEOF
then
  pass "plugin.json valid (strict supported fields & 3 suggestedPrompts)"
else
  fail "plugin.json validation failed"
fi

# 2. Validate pyproject.toml & setup.md exist and versions match
if python3 -B - "${ROOT}" <<'PYEOF'
import json, os, re, sys

root = sys.argv[1]
pyproject = os.path.join(root, "pyproject.toml")
setup_md = os.path.join(root, "setup.md")
init_py = os.path.join(root, "src", "ate_kit", "__init__.py")
plugin_json = os.path.join(root, "plugin.json")

for req in (pyproject, setup_md, init_py):
    if not os.path.isfile(req):
        print(f"Missing required file: {req}", file=sys.stderr)
        sys.exit(1)

with open(plugin_json, encoding="utf-8") as fh:
    pver = json.load(fh)["version"]
with open(pyproject, encoding="utf-8") as fh:
    ptxt = fh.read()
with open(init_py, encoding="utf-8") as fh:
    itxt = fh.read()

m_p = re.search(r'^version\s*=\s*"([^"]+)"', ptxt, re.MULTILINE)
m_i = re.search(r'^__version__\s*=\s*"([^"]+)"', itxt, re.MULTILINE)
if not m_p or not m_i or not (pver == m_p.group(1) == m_i.group(1)):
    print(f"Version mismatch: plugin.json={pver}, pyproject={m_p and m_p.group(1)}, __init__={m_i and m_i.group(1)}", file=sys.stderr)
    sys.exit(1)
PYEOF
then
  pass "pyproject.toml, setup.md, and package versions aligned"
else
  fail "Package metadata / version check failed"
fi

# 3. Validate rules/AGENTS.md exists, has no YAML frontmatter trap, and stays lite (< 1200 bytes)
RULE_FILE="${ROOT}/rules/AGENTS.md"
if [ -f "${RULE_FILE}" ]; then
  RULE_BYTES="$(wc -c < "${RULE_FILE}" | tr -d ' ')"
  if head -n 1 "${RULE_FILE}" | grep -q '^---$'; then
    fail "rules/AGENTS.md should not have YAML frontmatter"
  elif [ "${RULE_BYTES}" -gt 1200 ]; then
    fail "rules/AGENTS.md is too heavy (${RULE_BYTES} bytes > 1200 byte lite budget)"
  else
    pass "rules/AGENTS.md is lean (${RULE_BYTES} bytes)"
  fi
else
  fail "rules/AGENTS.md missing"
fi

# 4. Validate skills frontmatter, line count (50-200 lines), and relative markdown links
if python3 -B - "${ROOT}" <<'PYEOF'
import os, re, sys

root = sys.argv[1]
skills_dir = os.path.join(root, "skills")
skill_files = []
for entry in sorted(os.listdir(skills_dir)):
    p = os.path.join(skills_dir, entry, "SKILL.md")
    if os.path.isfile(p):
        skill_files.append((entry, p))

expected = {"substrate-workflow", "substrate-adopt", "substrate-ops", "substrate-perf", "substrate-fleet"}
found = {f for f, _ in skill_files}
if found != expected:
    print(f"Expected skills {sorted(expected)}, found {sorted(found)}", file=sys.stderr)
    sys.exit(1)

for folder, path in skill_files:
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    lines = text.splitlines()
    if len(lines) < 50:
        print(f"{path}: too short ({len(lines)} lines < 50)", file=sys.stderr)
        sys.exit(1)
    if len(lines) > 200:
        print(f"{path}: too verbose ({len(lines)} lines > 200)", file=sys.stderr)
        sys.exit(1)
    m = re.match(r'^---\n(.*?)\n---\n', text, re.DOTALL)
    if not m:
        print(f"{path}: missing YAML frontmatter", file=sys.stderr)
        sys.exit(1)
    fm = m.group(1)
    m_name = re.search(r'^name:\s*([a-z0-9-]+)\s*$', fm, re.MULTILINE)
    if not m_name or m_name.group(1) != folder:
        print(f"{path}: frontmatter name must match folder `{folder}`", file=sys.stderr)
        sys.exit(1)
    if "description:" not in fm:
        print(f"{path}: missing description in frontmatter", file=sys.stderr)
        sys.exit(1)
    for target in re.findall(r'\]\(([^)]+)\)', text):
        if target.startswith(("http://", "https://", "#")):
            continue
        resolved = os.path.normpath(os.path.join(os.path.dirname(path), target.split("#")[0]))
        if not os.path.exists(resolved):
            print(f"{path}: broken relative link `{target}` -> `{resolved}`", file=sys.stderr)
            sys.exit(1)
PYEOF
then
  pass "skills/*/SKILL.md valid (5 skills, frontmatter, 50-200 line budget, all links resolved)"
else
  fail "Skill validation failed"
fi

# 5. Validate bash syntax (including Bash 3.2 heredoc-in-$() regression check)
SCRIPT_ERR=0
for f in "${ROOT}"/scripts/*.sh "${ROOT}"/scripts/tests/*.sh; do
  [ -e "${f}" ] || continue
  if ! bash -n "${f}"; then
    fail "Syntax error in ${f}"
    SCRIPT_ERR=1
  fi
done
if python3 -B - "${ROOT}" <<'PYEOF'
import glob, os, re, sys

root = sys.argv[1]
bad = []
for pat in ("scripts/*.sh", "scripts/tests/*.sh"):
    for path in sorted(glob.glob(os.path.join(root, pat))):
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        if re.search(r'\$\([^)\n]*<<-?\s*[\'"]?[A-Za-z_]', text):
            bad.append(path)
if bad:
    print("Bash 3.2 incompatible heredoc inside $(...) detected in:", bad, file=sys.stderr)
    sys.exit(1)
PYEOF
then
  pass "No Bash 3.2 incompatible heredoc-in-\$() patterns in shell scripts"
else
  fail "Bash 3.2 compatibility check failed"
  SCRIPT_ERR=1
fi
if [ "${SCRIPT_ERR}" -eq 0 ]; then
  pass "All shell scripts pass bash -n syntax check"
fi

# 6. Validate all Python modules (in-memory compile so no __pycache__ is created)
PY_ERR=0
for pf in "${ROOT}"/src/ate_kit/*.py "${ROOT}"/scripts/*.py "${ROOT}"/scripts/tests/*.py; do
  [ -e "${pf}" ] || continue
  if ! python3 -B - "${pf}" <<'PYEOF'
import sys
with open(sys.argv[1], "r", encoding="utf-8") as fh:
    compile(fh.read(), sys.argv[1], "exec")
PYEOF
  then
    fail "${pf} failed Python syntax check"
    PY_ERR=1
  fi
done
if [ "${PY_ERR}" -eq 0 ]; then
  pass "All Python package and helper modules compile cleanly"
fi

if [ "${FAIL}" -gt 0 ]; then
  echo "Validation FAILED (${FAIL} issue(s))." >&2
  exit 1
fi
echo "Validation PASSED."
