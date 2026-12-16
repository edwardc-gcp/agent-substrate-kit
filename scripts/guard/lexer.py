"""POSIX/Bash shell lexer, work budget, and balanced-brace function scanner.

Pure Python 3 stdlib (3.8+) with zero internal dependencies. Handles quoting,
`$((...))` arithmetic, `$(...)`/backtick substitutions, `<(...)`/`>(...)` process
substitutions, array assignments, heredocs (`<<`, `<<-`), and subshell markers.
"""

import re
import time
from typing import Dict, List, Optional, Set, Tuple


class _BudgetExceeded(BaseException):
    """Subclass BaseException so `except Exception` can NEVER swallow the watchdog."""


class WorkBudget:
    __slots__ = ("deadline", "steps", "max_steps", "seen_substs", "unterminated")

    def __init__(self, max_seconds: float = 0.8, max_steps: int = 120000):
        self.deadline = time.monotonic() + max_seconds
        self.steps = 0
        self.max_steps = max_steps
        self.seen_substs: set = set()
        self.unterminated = False

    def tick(self, weight: int = 1):
        self.steps += weight
        if self.steps > self.max_steps or ((self.steps & 255) == 0 and time.monotonic() > self.deadline):
            raise _BudgetExceeded()


REDIR_AT_RE = re.compile(r"(\d*)(<<<|<<-|<<|>>|>&|<&|<>|>|<)")
FUNC_HEAD_RE = re.compile(
    r"(?:^|[\n;])[ \t]*(?:function[ \t]+)?([A-Za-z_][A-Za-z0-9_-]*)[ \t]*(?:\([ \t]*\))?[ \t]*\{"
)


class Token:
    __slots__ = ("text", "raw", "quoted", "substs", "proc_substs")

    def __init__(self, text: str, raw: str, quoted: bool = False, substs: Optional[List[str]] = None, proc_substs: Optional[List[str]] = None):
        self.text = text
        self.raw = raw
        self.quoted = quoted
        self.substs = substs or []
        self.proc_substs = proc_substs or []


class SimpleCommand:
    __slots__ = ("tokens", "heredocs", "here_strings", "redirs", "substs", "proc_substs", "marker")

    def __init__(self, marker: str = ""):
        self.tokens: List[Token] = []
        self.heredocs: List[Tuple[str, str, bool]] = []
        self.here_strings: List[str] = []
        self.redirs: List[Tuple[str, str]] = []
        self.substs: List[str] = []
        self.proc_substs: List[str] = []
        self.marker = marker


def _scan_balanced_arith(src: str, i: int, n: int) -> int:
    j, depth = i + 3, 2
    while j < n and depth > 0:
        if src[j] == "(":
            depth += 1
        elif src[j] == ")":
            depth -= 1
        j += 1
    return j


def _read_delim_word_simple(src: str, j: int, n: int) -> Tuple[str, int]:
    parts: List[str] = []
    while j < n and src[j] not in (" ", "\t", "\n", ";", "|", "&", "<", ">", "(", ")"):
        c = src[j]
        if c == "\\" and j + 1 < n:
            parts.append(src[j + 1])
            j += 2
        elif c in ("'", '"'):
            q = c
            j += 1
            while j < n and src[j] != q:
                parts.append(src[j])
                j += 1
            if j < n:
                j += 1
        else:
            parts.append(c)
            j += 1
    return "".join(parts), j


def _scan_cmd_subst(src: str, i: int, n: int, budget: WorkBudget, start_offset: int = 2) -> Tuple[str, int]:
    """Scan `$( ... )` or `<( ... )`, handling heredocs, `$'...'`, and `$((...))` shifts."""
    j, depth = i + start_offset, 1
    in_sq = in_dq = False
    pending_heredocs: List[Tuple[str, bool]] = []

    while j < n and depth > 0:
        budget.tick()
        c = src[j]
        if c == "\\" and not in_sq and j + 1 < n:
            j += 2
            continue
        if not in_sq and not in_dq and c == "$" and src[j:j + 3] == "$((":
            j = _scan_balanced_arith(src, j, n)
            continue
        if not in_sq and not in_dq and c == "$" and j + 1 < n and src[j + 1] == "'":
            j += 2
            while j < n and src[j] != "'":
                j += 2 if (src[j] == "\\" and j + 1 < n) else 1
            if j < n:
                j += 1
            else:
                budget.unterminated = True
            continue
        if c == "'" and not in_dq:
            in_sq = not in_sq
        elif c == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if c == "#" and (j == i + start_offset or src[j - 1] in (" ", "\t", "\n", ";", "(")):
                nl = src.find("\n", j)
                j = n if nl == -1 else nl
                continue
            if c == "<" and j + 1 < n and src[j + 1] == "<":
                if j + 2 < n and src[j + 2] == "<":
                    j += 3
                    continue
                strip_tabs = (j + 2 < n and src[j + 2] == "-")
                k = j + (3 if strip_tabs else 2)
                while k < n and src[k] in (" ", "\t"):
                    k += 1
                delim, k = _read_delim_word_simple(src, k, n)
                if delim:
                    pending_heredocs.append((delim, strip_tabs))
                j = k
                continue
            if c == "\n" and pending_heredocs:
                j += 1
                for delim, strip_tabs in pending_heredocs:
                    while j < n:
                        nl = src.find("\n", j)
                        line, j = (src[j:], n) if nl == -1 else (src[j:nl], nl + 1)
                        if (line.lstrip("\t") if strip_tabs else line) == delim:
                            break
                pending_heredocs = []
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return src[i + start_offset:j], j + 1
        j += 1

    if depth > 0 or in_sq or in_dq:
        budget.unterminated = True
    return src[i + start_offset:j], j


def _scan_backtick(src: str, i: int, n: int) -> Tuple[str, int]:
    j, out = i + 1, []
    while j < n:
        if src[j] == "\\" and j + 1 < n:
            out.append(src[j + 1] if src[j + 1] in ("`", "$", "\\") else "\\" + src[j + 1])
            j += 2
            continue
        if src[j] == "`":
            return "".join(out), j + 1
        out.append(src[j])
        j += 1
    return "".join(out), j


def _read_quoted_or_word(src: str, i: int, n: int, budget: WorkBudget) -> Tuple[str, str, bool, List[str], List[str], int]:
    text_parts: List[str] = []
    raw_start, quoted = i, False
    substs: List[str] = []
    proc_substs: List[str] = []

    # Array literal `ARR=(a b)` / `ARR+=(a b)` — capture `$(...)`/backticks inside
    m_arr_head = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\+?=\(", src[i:i + 80])
    if m_arr_head:
        j, depth = i + m_arr_head.end(), 1
        in_sq = in_dq = False
        while j < n and depth > 0:
            c = src[j]
            if c == "\\" and not in_sq and j + 1 < n:
                j += 2
                continue
            if c == "'" and not in_dq:
                in_sq = not in_sq
            elif c == '"' and not in_sq:
                in_dq = not in_dq
            elif not in_sq:
                if c == "$" and src[j:j + 2] == "$(":
                    inner, end = _scan_cmd_subst(src, j, n, budget)
                    if inner.strip():
                        substs.append(inner)
                    j = end
                    continue
                if c == "`":
                    inner, end = _scan_backtick(src, j, n)
                    if inner.strip():
                        substs.append(inner)
                    j = end
                    continue
                if not in_dq:
                    depth += 1 if c == "(" else (-1 if c == ")" else 0)
            j += 1
        raw_arr = src[raw_start:j]
        return raw_arr, raw_arr, False, substs, [], j

    while i < n:
        ch = src[i]
        if ch in ("<", ">") and i + 1 < n and src[i + 1] == "(":
            inner, end = _scan_cmd_subst(src, i, n, budget, start_offset=2)
            if inner.strip():
                proc_substs.append(inner)
            text_parts.append(src[i:end])
            i = end
            continue
        if ch in (" ", "\t", "\n", ";", "|", "&", "<", ">", "(", ")"):
            break
        if ch == "\\" and i + 1 < n:
            if src[i + 1] != "\n":
                text_parts.append(src[i + 1])
            i += 2
            continue
        if ch == "'":
            quoted = True
            end = src.find("'", i + 1)
            if end == -1:
                text_parts.append(src[i + 1:])
                budget.unterminated = True
                i = n
            else:
                text_parts.append(src[i + 1:end])
                i = end + 1
            continue
        if ch == "$" and i + 1 < n and src[i + 1] == "'":
            quoted = True
            i += 2
            while i < n and src[i] != "'":
                if src[i] == "\\" and i + 1 < n:
                    text_parts.append({"n": "\n", "t": "\t", "r": "\r"}.get(src[i + 1], src[i + 1]))
                    i += 2
                else:
                    text_parts.append(src[i])
                    i += 1
            if i < n:
                i += 1
            else:
                budget.unterminated = True
            continue
        if ch == '"':
            quoted = True
            i += 1
            closed = False
            while i < n:
                c = src[i]
                if c == '"':
                    i += 1
                    closed = True
                    break
                if c == "\\" and i + 1 < n:
                    nxt = src[i + 1]
                    if nxt == "\n":
                        i += 2
                    elif nxt in ('"', "\\", "$", "`"):
                        text_parts.append(nxt)
                        i += 2
                    else:
                        text_parts.append(c)
                        i += 1
                    continue
                if c == "$" and src[i:i + 3] == "$((":
                    end = _scan_balanced_arith(src, i, n)
                    text_parts.append(src[i:end])
                    i = end
                    continue
                if c == "$" and src[i:i + 2] == "$(":
                    inner, end = _scan_cmd_subst(src, i, n, budget)
                    if inner.strip():
                        substs.append(inner)
                    text_parts.append(src[i:end])
                    i = end
                    continue
                if c == "`":
                    inner, end = _scan_backtick(src, i, n)
                    if inner.strip():
                        substs.append(inner)
                    text_parts.append(src[i:end])
                    i = end
                    continue
                text_parts.append(c)
                i += 1
            if not closed:
                budget.unterminated = True
            continue
        if ch == "$" and src[i:i + 3] == "$((":
            end = _scan_balanced_arith(src, i, n)
            text_parts.append(src[i:end])
            i = end
            continue
        if ch == "$" and src[i:i + 2] == "$(":
            inner, end = _scan_cmd_subst(src, i, n, budget)
            if inner.strip():
                substs.append(inner)
            text_parts.append(src[i:end])
            i = end
            continue
        if ch == "`":
            inner, end = _scan_backtick(src, i, n)
            if inner.strip():
                substs.append(inner)
            text_parts.append(src[i:end])
            i = end
            continue
        text_parts.append(ch)
        i += 1

    return "".join(text_parts), src[raw_start:i], quoted, substs, proc_substs, i


def _extract_unquoted_heredoc_substs(body: str, budget: WorkBudget) -> List[str]:
    if "$(" not in body and "`" not in body:
        return []
    found: List[str] = []
    i, n = 0, len(body)
    while i < n:
        c = body[i]
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        if c == "$" and body[i:i + 3] == "$((":
            i = _scan_balanced_arith(body, i, n)
            continue
        if c == "$" and body[i:i + 2] == "$(":
            inner, end = _scan_cmd_subst(body, i, n, budget)
            if inner.strip():
                found.append(inner)
            i = end
            continue
        if c == "`":
            inner, end = _scan_backtick(body, i, n)
            if inner.strip():
                found.append(inner)
            i = end
            continue
        i += 1
    return found


def lex_shell(src: str, budget: WorkBudget) -> List[List[SimpleCommand]]:
    src = src.replace("\r\n", "\n")
    pipelines: List[List[SimpleCommand]] = []
    cur_pipe: List[SimpleCommand] = []
    cur_cmd = SimpleCommand()
    pending_heredocs: List[Tuple[SimpleCommand, str, bool, bool]] = []

    def finish_cmd():
        nonlocal cur_cmd
        if cur_cmd.tokens or cur_cmd.heredocs or cur_cmd.here_strings or cur_cmd.redirs or cur_cmd.proc_substs:
            cur_pipe.append(cur_cmd)
        cur_cmd = SimpleCommand()

    def finish_pipe():
        nonlocal cur_pipe
        finish_cmd()
        if cur_pipe:
            pipelines.append(cur_pipe)
            cur_pipe = []

    i, n = 0, len(src)
    while i < n:
        budget.tick()
        ch = src[i]
        if ch in (" ", "\t"):
            i += 1
            continue
        if ch == "\\" and i + 1 < n and src[i + 1] == "\n":
            i += 2
            continue
        if ch == "#":
            nl = src.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch == "\n":
            finish_pipe()
            i += 1
            if pending_heredocs:
                for target_cmd, delim, strip_tabs, delim_quoted in pending_heredocs:
                    body_lines: List[str] = []
                    while i < n:
                        nl = src.find("\n", i)
                        line, i = (src[i:], n) if nl == -1 else (src[i:nl], nl + 1)
                        if (line.lstrip("\t") if strip_tabs else line) == delim:
                            break
                        body_lines.append(line)
                    body_str = "\n".join(body_lines)
                    target_cmd.heredocs.append((delim, body_str, delim_quoted))
                    if not delim_quoted:
                        target_cmd.substs.extend(_extract_unquoted_heredoc_substs(body_str, budget))
                pending_heredocs = []
            continue
        if ch == ";":
            finish_pipe()
            i += 1
            continue
        if ch == "|":
            if i + 1 < n and src[i + 1] == "|":
                finish_pipe()
                i += 2
            else:
                finish_cmd()
                i += 2 if (i + 1 < n and src[i + 1] == "&") else 1
            continue
        if ch == "&":
            if i + 1 < n and src[i + 1] == "&":
                finish_pipe()
                i += 2
                continue
            if i + 1 < n and src[i + 1] == ">":
                op = "&>>" if src[i:i + 3] == "&>>" else "&>"
                i += len(op)
                while i < n and src[i] in (" ", "\t"):
                    i += 1
                t_val, _, _, t_sub, t_ps, i = _read_quoted_or_word(src, i, n, budget)
                cur_cmd.redirs.append((op, t_val))
                cur_cmd.substs.extend(t_sub)
                cur_cmd.proc_substs.extend(t_ps)
                continue
            finish_pipe()
            i += 1
            continue
        if ch in ("(", ")"):
            finish_pipe()
            pipelines.append([SimpleCommand(marker="SUBSHELL_OPEN" if ch == "(" else "SUBSHELL_CLOSE")])
            i += 1
            continue
        if ch in ("{", "}") and (i + 1 >= n or src[i + 1] in (" ", "\t", "\n", ";", "|", "&")):
            finish_pipe()
            i += 1
            continue
        if ch in ("<", ">") and i + 1 < n and src[i + 1] == "(":
            text, raw, quoted, substs, proc_substs, i = _read_quoted_or_word(src, i, n, budget)
            cur_cmd.tokens.append(Token(text, raw, quoted, substs, proc_substs))
            cur_cmd.substs.extend(substs)
            cur_cmd.proc_substs.extend(proc_substs)
            continue
        m_fd = REDIR_AT_RE.match(src, i)
        if m_fd:
            op = m_fd.group(2)
            i = m_fd.end()
            while i < n and src[i] in (" ", "\t"):
                i += 1
            if op == "<<<":
                val, _, _, sub, ps, i = _read_quoted_or_word(src, i, n, budget)
                cur_cmd.here_strings.append(val)
                cur_cmd.substs.extend(sub)
                cur_cmd.proc_substs.extend(ps)
            elif op in ("<<", "<<-"):
                delim, d_raw, d_quoted, _, _, i = _read_quoted_or_word(src, i, n, budget)
                if delim:
                    pending_heredocs.append((cur_cmd, delim, op == "<<-", d_quoted or (d_raw != delim)))
            else:
                target, _, _, sub, ps, i = _read_quoted_or_word(src, i, n, budget)
                cur_cmd.redirs.append((op, target))
                cur_cmd.substs.extend(sub)
                cur_cmd.proc_substs.extend(ps)
            continue
        text, raw, quoted, substs, proc_substs, i = _read_quoted_or_word(src, i, n, budget)
        if text or quoted:
            cur_cmd.tokens.append(Token(text, raw, quoted, substs, proc_substs))
            cur_cmd.substs.extend(substs)
            cur_cmd.proc_substs.extend(proc_substs)

    finish_pipe()
    return pipelines


def extract_local_functions(src: str, funcs: Dict[str, str], skip_names: Set[str]) -> str:
    """Linear O(N) balanced-brace scanner for `name() { ... }` / `function name { ... }`."""
    if "{" not in src or "}" not in src:
        return src
    out_parts: List[str] = []
    pos, n = 0, len(src)
    for m in FUNC_HEAD_RE.finditer(src):
        if m.start() < pos:
            continue
        fname = m.group(1)
        if fname in skip_names:
            continue
        brace_open = m.end() - 1
        j, depth = brace_open + 1, 1
        in_sq = in_dq = False
        while j < n and depth > 0:
            c = src[j]
            if c == "\\" and not in_sq and j + 1 < n:
                j += 2
                continue
            if c == "'" and not in_dq:
                in_sq = not in_sq
            elif c == '"' and not in_sq:
                in_dq = not in_dq
            elif not in_sq:
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        break
            j += 1
        if depth == 0:
            fbody = src[brace_open + 1:j].strip()
            if fbody:
                funcs[fname] = fbody
                sep = src[m.start()] if src[m.start()] in ("\n", ";") else ""
                out_parts.append(src[pos:m.start()] + sep + "\n")
                pos = j + 1
    if pos == 0:
        return src
    out_parts.append(src[pos:])
    return "".join(out_parts)
