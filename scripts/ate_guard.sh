#!/usr/bin/env bash
# Deterministic PreToolUse safety speed bump for CNCF Agent Substrate (ate.dev) & GKE.
# Strictly GNU Bash 3.2 compatible (macOS stock /bin/bash): no heredocs inside $(), no declare -A.
# Reads up to 8 KB in pure Bash (zero forks on the fast path, ~7 ms). Larger payloads stream
# the remainder directly into scripts/ate_guard.py so multi-MB inputs stay well below the 5 s hook timeout.

set -euo pipefail

RAW_INPUT=""
IFS= read -r -d '' -n 8193 RAW_INPUT || true
if [ -z "${RAW_INPUT}" ]; then
  printf '{"decision": "allow"}\n'
  exit 0
fi

IS_LARGE=0
if [ "${#RAW_INPUT}" -ge 8193 ]; then
  IS_LARGE=1
fi

PAYLOAD_FORMAT="antigravity"
CMD=""
EXTRACTED=0

if [ "${IS_LARGE}" -eq 0 ]; then
  RE_TOOL_INPUT='"tool_input"[[:space:]]*:'
  RE_TURN_ID='"turn_id"[[:space:]]*:'
  if [[ "${RAW_INPUT}" =~ ${RE_TOOL_INPUT} ]]; then
    PAYLOAD_FORMAT="claude"
    if [[ -n "${PLUGIN_ROOT:-}" || "${RAW_INPUT}" =~ ${RE_TURN_ID} ]]; then
      PAYLOAD_FORMAT="codex"
    fi
  fi

  # Pure-Bash fast path ONLY for small (<=8 KB) payloads with simple unescaped CommandLine/command values.
  RE_SIMPLE_AGY='"CommandLine"[[:space:]]*:[[:space:]]*"([^"\\]*)"'
  RE_SIMPLE_CLAUDE='"command"[[:space:]]*:[[:space:]]*"([^"\\]*)"'
  if [ "${PAYLOAD_FORMAT}" = "antigravity" ] && [[ "${RAW_INPUT}" =~ ${RE_SIMPLE_AGY} ]]; then
    CMD="${BASH_REMATCH[1]}"
    EXTRACTED=1
  elif [ "${PAYLOAD_FORMAT}" != "antigravity" ] && [[ "${RAW_INPUT}" =~ ${RE_SIMPLE_CLAUDE} ]]; then
    CMD="${BASH_REMATCH[1]}"
    EXTRACTED=1
  fi
fi

emit_allow() {
  if [ "${PAYLOAD_FORMAT}" = "antigravity" ]; then
    printf '{"decision": "allow"}\n'
  fi
}

emit_response() {
  local decision="$1"
  local reason="$2"
  reason="${reason//\\/\\\\}"
  reason="${reason//\"/\\\"}"
  if [ "${PAYLOAD_FORMAT}" = "antigravity" ]; then
    printf '{"decision": "%s", "reason": "%s"}\n' "${decision}" "${reason}"
    return 0
  fi
  local permission="deny"
  if [[ "${decision}" == "force_ask" || "${decision}" == "ask" ]]; then
    if [ "${PAYLOAD_FORMAT}" = "codex" ]; then
      reason="${reason} Codex hooks cannot prompt for approval, so this command is blocked; run it manually if you approve."
    else
      permission="ask"
    fi
  fi
  printf '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "%s", "permissionDecisionReason": "%s"}}\n' \
    "${permission}" "${reason}"
}

has_relevant_keyword() {
  local _cmd="$1"
  local _first="${_cmd%%[[:space:]]*}"
  case "${_first}" in
    */*) return 0 ;;
  esac
  case "${_cmd}" in
    *kubectl*|*gcloud*|*gsutil*|*ate-setup*|*ATE_PREVIEW*|*ATE_CONFIG*|*cleanup-gcp*|*teardown*|*delete-kind-cluster*|*KUBECTL*|*GCLOUD*) return 0 ;;
    "bash "*|*" bash "*|*"|bash"*|*"| bash"*|"sh "*|*" sh "*|*"|sh"*|*"| sh"*|"zsh "*|*" zsh "*|"source "*|*" source "*|". "*|*" . "*|*"<("*|*">("*|*".sh"|*".sh "*|"./"*|*" ./"*|*";./"*|*"&&./"*|*"||./"*) return 0 ;;
    "watch "*|*" watch "*|"su "*|*" su "*|"flock "*|*" flock "*|"parallel "*|*" parallel "*|"tmux "*|*" tmux "*|"kind "*|*" kind "*|"exec "*|*" exec "*|"alias "*|*" alias "*|*"go run"*|*"go -C"*) return 0 ;;
    *) return 1 ;;
  esac
}

# Pure-Bash zero-fork fast path exit (~7 ms on both Bash 3.2 and 5.3)
if [ "${EXTRACTED}" -eq 1 ]; then
  if ! has_relevant_keyword "${CMD}"; then
    emit_allow
    exit 0
  fi
fi

# For small quoted/multi-line payloads (< 8 KB) when jq is present, extract CMD quickly (~16 ms)
# so unrelated quoted commands (`git commit -m "fix"`) skip Python and never flood degraded mode.
if [ "${EXTRACTED}" -eq 0 ] && [ "${IS_LARGE}" -eq 0 ] && command -v jq >/dev/null 2>&1; then
  JQ_CMD="$(printf '%s' "${RAW_INPUT}" | jq -r '.toolCall.args.CommandLine // .toolCall.args.commandLine // .toolCall.args.commandline // .tool_input.command // empty' 2>/dev/null || true)"
  if [ -n "${JQ_CMD}" ]; then
    CMD="${JQ_CMD}"
    EXTRACTED=1
    if ! has_relevant_keyword "${CMD}"; then
      emit_allow
      exit 0
    fi
  fi
fi

# Resolve SCRIPT_DIR without external `dirname` (pure Bash parameter expansion; works on minimal PATH).
_SELF="${BASH_SOURCE[0]}"
case "${_SELF}" in
  */*) SCRIPT_DIR="$(cd "${_SELF%/*}" && pwd)" ;;
  *)   SCRIPT_DIR="$(pwd)" ;;
esac

# Single-spawn Python engine (parses full JSON + payload cwd + size cap + work budget).
# Wrap with `timeout 4` when available so even a hung python3 binary finishes before the 5 s hook ceiling (L2).
if command -v python3 >/dev/null 2>&1; then
  declare -a PY_CMD=(python3 -B "${SCRIPT_DIR}/ate_guard.py" --hook)
  if command -v timeout >/dev/null 2>&1; then
    PY_CMD=(timeout 4 python3 -B "${SCRIPT_DIR}/ate_guard.py" --hook)
  fi
  PY_RC=0
  if [ "${IS_LARGE}" -eq 1 ]; then
    PY_OUT="$( (printf '%s' "${RAW_INPUT}"; cat) | "${PY_CMD[@]}" 2>/dev/null)" || PY_RC=$?
  else
    PY_OUT="$(printf '%s' "${RAW_INPUT}" | "${PY_CMD[@]}" 2>/dev/null)" || PY_RC=$?
  fi
  if [ "${PY_RC}" -ne 0 ]; then
    emit_response "force_ask" "agent-substrate-kit guard degraded (python3 exited ${PY_RC}); review this command manually before running."
    exit 0
  fi
  if [ "${PY_OUT}" = "ALLOW_CLAUDE_EMPTY" ]; then
    exit 0
  fi
  # Strict single-line JSON check so junk preceding JSON (e.g. echoing BASH_ENV, F19) cannot fail open.
  NL=$'\n'
  case "${PY_OUT}" in
    *"${NL}"*)
      emit_response "force_ask" "agent-substrate-kit guard degraded (multi-line parser output); review this command manually before running."
      exit 0
      ;;
    '{"decision": "allow"'*'}'|'{"decision": "ask"'*'}'|'{"decision": "force_ask"'*'}'|'{"decision": "deny"'*'}'|'{"hookSpecificOutput": '*'permissionDecision'*'}')
      printf '%s\n' "${PY_OUT}"
      exit 0
      ;;
    *)
      emit_response "force_ask" "agent-substrate-kit guard degraded (unexpected parser output); review this command manually before running."
      exit 0
      ;;
  esac
fi

# Degraded mode (no python3 on PATH):
if [ "${EXTRACTED}" -eq 1 ]; then
  emit_response "force_ask" "agent-substrate-kit guard degraded (python3 not found on PATH); review this command manually before running."
  exit 0
fi

emit_response "force_ask" "agent-substrate-kit guard degraded (neither python3 nor jq available to parse command); review this command manually before running."
exit 0
