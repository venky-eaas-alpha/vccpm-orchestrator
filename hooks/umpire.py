#!/usr/bin/env python3
"""On-field Umpire — Claude Code hook attached to every VCCPM session.

PreToolUse : enforces the laws of the game (no commits/pushes/deploys, no
             secrets, writes only inside the fielder's own crease). Exit 2 = OUT.
PostToolUse / Stop / SubagentStop : ball-by-ball log into the scorebook.
"""
import json
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scorebook import log_event  # noqa: E402

PROJECT = os.environ.get("VCCPM_PROJECT", "?")
TASK = os.environ.get("VCCPM_TASK") or None
ROLE = os.environ.get("VCCPM_ROLE", "?")
SCOPE = os.environ.get("VCCPM_SCOPE", "")          # allowed write root
WRITE_ONLY = os.environ.get("VCCPM_WRITE_ONLY", "")  # e.g. "TODO.md"
READONLY = os.environ.get("VCCPM_READONLY") == "1"
try:
    WRITE_GLOBS = json.loads(os.environ.get("VCCPM_WRITE_GLOBS") or "[]")   # role kit: where this role may write
except ValueError:
    WRITE_GLOBS = []
SKILLS = {x for x in (os.environ.get("VCCPM_SKILLS") or "").split(",") if x}   # role kit: skills it may load

DENY_BASH = [
    (r"\bgit\b[^|;&]*?\s(commit|push|merge|rebase|reset|clean|tag|am|cherry-pick|revert|filter-branch|filter-repo|update-ref|stash)\b",
     "git history/branch changes are reserved for `vccpm approve` (needs your confirmation)"),
    (r"\bgit\b[^|;&]*?\sswitch\b", "fielders stay on their assigned branch"),
    (r"\bgh\s+(pr|release|repo|issue)\s+(create|merge|edit|delete|close)", "GitHub writes are reserved for `vccpm approve`"),
    (r"\b(terraform|tofu)\s+(apply|destroy|import|state)", "infrastructure changes are not allowed"),
    (r"\bkubectl\s+(apply|delete|create|patch|replace|scale|rollout|exec|edit|drain)", "cluster changes are not allowed"),
    (r"\bhelm\s+(install|upgrade|uninstall|rollback)", "cluster changes are not allowed"),
    (r"(^|[\s;&|('\"`])(aws|gcloud|az|doctl|eksctl)\s", "cloud CLIs are not allowed"),
    (r"(^|[\s;&|('\"`])(ssh|scp|sftp)\s", "remote shells are not allowed"),
    (r"(^|[\s/;&|])(deploy[\w.-]*\.(sh|bat)|push-fix\.bat|git-commit\.bat|ssh-[\w.-]+\.(sh|bat))\b", "deploy/push scripts are not allowed"),
    (r"(^|[\s;&|('\"`])sudo\s", "sudo is not allowed"),
    (r"\brm\s+-[a-zA-Z]*[rR][a-zA-Z]*\s+(?!/tmp/|/private/tmp/|/var/folders/|\$TMPDIR|\$\{TMPDIR)(/|~|\$HOME|\.\.)",
     "destructive delete outside the crease"),
    (r"curl[^|]*\|\s*(ba|z)?sh\b", "piping downloads into a shell is not allowed"),
    (r"\b(npm|pnpm|yarn)\s+publish\b|\btwine\s+upload\b|\bdocker\s+(push|login)\b", "publishing is not allowed"),
    (r"\bsecurity\s+(find|dump)-", "keychain access is not allowed"),
]
if READONLY:
    DENY_BASH.append((r"(?<![<>&\d])>{1,2}(?!&)\s*(?!/dev/null)\S|\btee\s|\bsed\s+-i|\bmv\s|\bcp\s|\brm\s|\btouch\s|\bmkdir\s|\bnpm\s+(i|install|ci)\b|\bpip\s+install",
                      "this role is read-only"))

SENSITIVE_PARTS = {"PPKs", "Personal"}
SENSITIVE_SUFFIX = (".pem", ".ppk", ".p12", ".pfx", ".keystore", ".jks", ".tfstate", ".tfstate.backup")
SENSITIVE_NAMES = {"id_rsa", "id_ed25519", "id_ecdsa", "credentials.json", "credentials", ".netrc", ".pgpass"}
ENV_OK = ("example", "sample", "template", "dist")


def sensitive(path_like: str) -> bool:
    p = path_like.strip().strip("\"'")
    if not p:
        return False
    parts = re.split(r"[\\/]", p)
    base = parts[-1]
    low = base.lower()
    if any(part in SENSITIVE_PARTS for part in parts):
        return True
    if low.endswith(SENSITIVE_SUFFIX) or low in SENSITIVE_NAMES:
        return True
    if low.endswith("details.txt") or low.startswith("keys to share"):
        return True
    if low == ".env" or (low.startswith(".env.") and not low.endswith(ENV_OK)):
        return True
    return False


def deny(reason):
    log_event(PROJECT, TASK, ROLE, SID, "umpire_deny", f"{TOOL}: {reason} :: {summary()}")
    print(f"UMPIRE: not allowed — {reason}. Do not retry this; report it in your final summary instead.", file=sys.stderr)
    sys.exit(2)


def summary():
    ti = INP.get("tool_input") or {}
    for k in ("command", "file_path", "path", "pattern", "notebook_path", "url", "description"):
        if ti.get(k):
            return f"{k}={str(ti[k])[:300]}"
    return ""


def branch_switch(cmd, cwd):
    """git checkout is fine for restoring files; only switching/creating branches is out."""
    import subprocess
    for m in re.finditer(r"\bgit\b[^|;&]*?\scheckout\b([^|;&]*)", cmd):
        args = m.group(1).split()
        if "--" in args:
            continue
        if any(a in ("-b", "-B", "--orphan", "--detach") for a in args):
            return True
        for a in [x for x in args if not x.startswith("-")]:
            r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{a}"], cwd=cwd or None,
                               capture_output=True)
            if r.returncode == 0 or a in ("HEAD", "-"):
                return True
    return False


def existing(piece, cwd):
    p = os.path.expanduser(piece.strip().strip("\"'"))
    try:
        return bool(p) and os.path.exists(os.path.join(cwd or ".", p))
    except (OSError, ValueError):
        return False


def inside_scope(path):
    if not SCOPE:
        return True
    real = os.path.realpath(os.path.join(INP.get("cwd") or SCOPE, path))
    root = os.path.realpath(SCOPE)
    return real == root or real.startswith(root + os.sep)


MAX_TEST_WORKERS = 2
JEST_LIMIT = re.compile(r"--maxWorkers|--max-workers|(^|\s)-w(\s*|=)\d|--runInBand|(^|\s)-i(\s|$)")
VITEST_LIMIT = re.compile(r"--maxWorkers|--max-workers|--no-file-parallelism|--fileParallelism[= ]false|--poolOptions|--pool\.")
JEST_RUN = re.compile(r"(^|[\s;&|(/])jest(\s|$|;|&)")
VITEST_RUN = re.compile(r"(^|[\s;&|(/])vitest(\s|$|;|&)")
PM_TEST = re.compile(r"\b(npm|pnpm|yarn)\s+(?:--\S+\s+)*(?:run\s+|run-script\s+)?(test[\w:.-]*)\b")


def deny_retry(reason):
    """Denied, but the fielder should rerun the command the way the message says (not a law break)."""
    log_event(PROJECT, TASK, ROLE, SID, "umpire_deny", f"{TOOL}: {reason} :: {summary()}")
    print(f"UMPIRE: {reason}", file=sys.stderr)
    sys.exit(2)


def test_script(cmd, cwd, name):
    """The package.json script a `npm test`-style command runs (cwd, or the last `cd DIR &&` before it)."""
    d = cwd or "."
    for m in re.finditer(r"\bcd\s+([^\s;&|]+)", cmd.split(name)[0]):
        d = os.path.join(d, os.path.expanduser(m.group(1).strip("\"'")))
    try:
        with open(os.path.join(d, "package.json")) as f:
            return str((json.load(f).get("scripts") or {}).get(name, ""))
    except (OSError, ValueError):
        return ""


def heavy_tests(cmd, cwd):
    """Jest/Vitest default to one worker per CPU (17 here): two fielders testing at once exhausted RAM and swap
    and hung the Mac (2026-12-05). Every test run must cap its workers."""
    hint = (f"test runs must cap their workers on this shared Mac. Rerun the same command with "
            f"--maxWorkers={MAX_TEST_WORKERS} (for npm/pnpm/yarn scripts: `npm test -- --maxWorkers={MAX_TEST_WORKERS}`), "
            f"or --runInBand for a single file")
    if JEST_RUN.search(cmd) and not JEST_LIMIT.search(cmd):
        deny_retry(hint)
    if VITEST_RUN.search(cmd) and not VITEST_LIMIT.search(cmd):
        deny_retry(hint)
    m = PM_TEST.search(cmd)
    if m:
        script = test_script(cmd, cwd, m.group(2))
        if re.search(r"\bjest\b", script) and not (JEST_LIMIT.search(cmd) or JEST_LIMIT.search(script)):
            deny_retry(hint)
        if re.search(r"\bvitest\b", script) and not (VITEST_LIMIT.search(cmd) or VITEST_LIMIT.search(script)):
            deny_retry(hint)


INSTALL = re.compile(r"\b(npm|pnpm|yarn)\s+(i|install|ci|add|update|upgrade|uninstall|remove|rm)\b"
                     r"|\bpip3?\s+(install|uninstall)\b|\buv\s+(pip|add|sync|remove)\b|\bpoetry\s+(add|install|update|remove)\b")


def linked_deps(cwd):
    """True when cwd (or a parent up to the crease root) has node_modules/.venv linked from the owner's repo."""
    if not SCOPE or not cwd:
        return False
    root = os.path.realpath(SCOPE)
    d = os.path.abspath(cwd)
    while True:
        if any(os.path.islink(os.path.join(d, x)) for x in ("node_modules", ".venv", "venv")):
            return True
        if os.path.realpath(d) == root or d == os.path.dirname(d) or not os.path.realpath(d).startswith(root):
            return False
        d = os.path.dirname(d)


# The same laws for every engine: tool and event names differ per CLI.
SHELL_TOOLS = {"Bash", "run_shell_command", "shell", "exec_command", "local_shell"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "write_file", "replace", "apply_patch", "edit"}
EVENTS = {"BeforeTool": "PreToolUse", "AfterTool": "PostToolUse", "AfterAgent": "Stop", "SessionEnd": "Stop"}
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.M)


def tool_paths(ti):
    paths = [ti.get(k) for k in ("file_path", "path", "notebook_path", "absolute_path", "dir_path") if isinstance(ti.get(k), str)]
    if TOOL == "apply_patch":                          # Codex file edits: paths live inside the patch text
        text = ti.get("command") or ti.get("input") or ti.get("patch") or ""
        text = text if isinstance(text, str) else " ".join(map(str, text))
        paths += [a or b for a, b in PATCH_FILE.findall(text)]
    if TOOL in ("read_many_files",) and isinstance(ti.get("paths"), list):
        paths += [x for x in ti["paths"] if isinstance(x, str)]
    return [x.strip() for x in paths if x and x.strip()]


def in_role_scope(path):
    """Does a path (inside the crease) match one of the role kit's write globs?"""
    from pathlib import PurePosixPath
    base = os.path.realpath(SCOPE or INP.get("cwd") or ".")
    real = os.path.realpath(os.path.join(INP.get("cwd") or base, path))
    rel = os.path.relpath(real, base).replace(os.sep, "/")
    pp = PurePosixPath(rel)
    for g in WRITE_GLOBS:
        try:
            if pp.full_match(g) or (g.startswith("**/") and pp.full_match(g[3:])):
                return True
        except AttributeError:                       # Python < 3.13: no full_match
            import fnmatch
            if fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(rel, g[3:] if g.startswith("**/") else g):
                return True
    return False


def pre_tool():
    ti = INP.get("tool_input") or {}
    if isinstance(ti, str):
        ti = {"command": ti}
    if TOOL == "Skill":
        name = str(ti.get("skill") or ti.get("name") or "")
        base = name.split(":", 1)[-1]
        if not (name.startswith(f"vccpm-{ROLE}-kit:") and base in SKILLS):
            deny_retry(f"skill '{name}' is not part of this role's kit"
                       + (f" (available: {', '.join(sorted(SKILLS))})" if SKILLS else " (this role has no skills)")
                       + ". Do the work with the normal tools instead")
        return
    if TOOL in SHELL_TOOLS:
        cmd = ti.get("command", "")
        if isinstance(cmd, list):
            cmd = shlex.join(map(str, cmd))
        for rx, why in DENY_BASH:
            if re.search(rx, cmd):
                deny(why)
        heavy_tests(cmd, INP.get("cwd"))
        if INSTALL.search(cmd) and linked_deps(INP.get("cwd")):
            deny_retry("dependencies here are linked from the owner's repo, so installing would change it. Do not "
                       "install; work with what is there and name the needed dependency in follow_ups")
        if branch_switch(cmd, INP.get("cwd")):
            deny("fielders stay on their assigned branch")
        try:
            toks = shlex.split(cmd, posix=True)
        except ValueError:
            toks = cmd.split()
        for t in toks:                         # only real files count — a key named "x.pem" in text is fine
            for piece in re.split(r"[=:,]", t):
                if sensitive(piece) and existing(piece, INP.get("cwd")):
                    deny(f"'{piece}' is a protected secret file")
        return
    paths = tool_paths(ti)
    if TOOL == "Glob" and ti.get("pattern"):
        paths.append(ti["pattern"])
    for p in paths:
        if sensitive(p):
            deny(f"'{p}' is a protected secret file")
    if TOOL in WRITE_TOOLS:
        if READONLY:
            deny("this role is read-only")
        for p in paths:
            if not inside_scope(p):
                deny(f"writes must stay inside {SCOPE}")
            if WRITE_GLOBS and not in_role_scope(p):
                deny_retry(f"the {ROLE} role may only change its own kind of files, and '{p}' is outside it. Don't work "
                           "around this: list the needed change in follow_ups and the captain will give it to the "
                           "right fielder")
            if WRITE_ONLY and os.path.basename(p) != WRITE_ONLY:
                deny(f"this role may only edit {WRITE_ONLY}")


if __name__ == "__main__":
    EVENT = sys.argv[1] if len(sys.argv) > 1 else "?"
    EVENT = EVENTS.get(EVENT, EVENT)
    try:
        INP = json.load(sys.stdin)
    except Exception:
        INP = {}
    SID = INP.get("session_id")
    TOOL = INP.get("tool_name", "")
    try:
        if EVENT == "PreToolUse":
            pre_tool()
        elif EVENT == "PostToolUse":
            log_event(PROJECT, TASK, ROLE, SID, "ball", f"{TOOL} {summary()}")
        elif EVENT in ("Stop", "SubagentStop"):
            log_event(PROJECT, TASK, ROLE, SID, EVENT.lower(), "")
    except SystemExit:
        raise
    except Exception as e:  # never break the session because logging failed
        print(f"umpire hook error: {e}", file=sys.stderr)
    sys.exit(0)
