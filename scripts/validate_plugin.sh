#!/usr/bin/env bash
# Validates plugin manifest fields, hook JSON, skill frontmatter, relative links,
# rule token budget, and shell script syntax.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FAIL=0

pass() { echo "[PASS] $1"; }
fail() { echo "[FAIL] $1" >&2; FAIL=$((FAIL + 1)); }

# 1. Validate plugin.json schema (strict Antigravity-supported top-level keys)
if python3 - "${ROOT}/plugin.json" <<'PYEOF'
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

# 2. Validate root hooks.json structure & command script existence
if python3 - "${ROOT}" <<'PYEOF'
import json, os, sys

root = sys.argv[1]
with open(os.path.join(root, "hooks.json"), "r", encoding="utf-8") as fh:
    hooks = json.load(fh)

if not isinstance(hooks, dict) or not hooks:
    print("hooks.json must be a non-empty object of named hooks", file=sys.stderr)
    sys.exit(1)

for name, spec in hooks.items():
    if "PreToolUse" not in spec:
        print(f"Hook `{name}` missing PreToolUse", file=sys.stderr)
        sys.exit(1)
    for group in spec["PreToolUse"]:
        if "matcher" not in group or "hooks" not in group:
            print(f"Hook `{name}` PreToolUse group missing matcher/hooks", file=sys.stderr)
            sys.exit(1)
        for h in group["hooks"]:
            cmd = h.get("command", "")
            if "./scripts/ate_guard.sh" in cmd and not os.path.isfile(os.path.join(root, "scripts/ate_guard.sh")):
                print("Referenced script scripts/ate_guard.sh not found", file=sys.stderr)
                sys.exit(1)
PYEOF
then
  pass "hooks.json valid (Antigravity root named-hook schema)"
else
  fail "hooks.json validation failed"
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

# 4. Validate skills frontmatter, line count (< 200 lines), and relative markdown links
if python3 - "${ROOT}" <<'PYEOF'
import os, re, sys

root = sys.argv[1]
skills_dir = os.path.join(root, "skills")
skill_files = []
for entry in sorted(os.listdir(skills_dir)):
    p = os.path.join(skills_dir, entry, "SKILL.md")
    if os.path.isfile(p):
        skill_files.append((entry, p))

if not skill_files:
    print("No skills found under skills/", file=sys.stderr)
    sys.exit(1)

for folder, path in skill_files:
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    lines = text.splitlines()
    if len(lines) < 50:
        print(f"{path}: too short ({len(lines)} lines < 50 minimum cardinality)", file=sys.stderr)
        sys.exit(1)
    if len(lines) > 200:
        print(f"{path}: too verbose ({len(lines)} lines > 200 lite limit)", file=sys.stderr)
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
    # Verify relative markdown links resolve on disk
    for target in re.findall(r'\]\(([^)]+)\)', text):
        if target.startswith(("http://", "https://", "#")):
            continue
        resolved = os.path.normpath(os.path.join(os.path.dirname(path), target.split("#")[0]))
        if not os.path.exists(resolved):
            print(f"{path}: broken relative link `{target}` -> `{resolved}`", file=sys.stderr)
            sys.exit(1)
PYEOF
then
  pass "skills/*/SKILL.md valid (frontmatter, 50-200 line budget, all relative links resolved)"
else
  fail "Skill validation failed"
fi

# 5. Validate bash syntax (including Bash 3.2 heredoc-in-$() regression check) and Python syntax
SCRIPT_ERR=0
for f in "${ROOT}"/scripts/*.sh "${ROOT}"/scripts/tests/*.sh; do
  [ -e "${f}" ] || continue
  if ! bash -n "${f}"; then
    fail "Syntax error in ${f}"
    SCRIPT_ERR=1
  fi
done
if python3 - "${ROOT}" <<'PYEOF'
import glob, os, re, sys

root = sys.argv[1]
bad = []
for pat in ("scripts/*.sh", "scripts/tests/*.sh"):
    for path in sorted(glob.glob(os.path.join(root, pat))):
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        # GNU Bash 3.2 (macOS /bin/bash) fails to parse heredocs (`<<`) inside `$(...)`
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

# 6. Validate all standalone Python helpers (in-memory compile so no __pycache__ is created)
PY_ERR=0
for pf in "${ROOT}"/scripts/*.py "${ROOT}"/scripts/guard/*.py "${ROOT}"/scripts/tests/*.py; do
  [ -e "${pf}" ] || continue
  if ! python3 - "${pf}" <<'PYEOF'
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
  pass "All Python helper scripts compile cleanly"
fi

if [ "${FAIL}" -gt 0 ]; then
  echo "Plugin validation FAILED (${FAIL} issue(s))." >&2
  exit 1
fi
echo "Plugin validation PASSED."
