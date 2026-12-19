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

SENSITIVE_SUFFIX = (".pem", ".ppk", ".p12", ".pfx", ".keystore", ".jks", ".kdbx", ".tfstate", ".tfstate.backup")
SENSITIVE_NAMES = {"id_rsa", "id_dsa", "id_ed25519", "id_ecdsa", "credentials.json", "credentials", ".netrc", ".pgpass",
                   ".git-credentials", ".vault-token", ".htpasswd"}
ENV_OK = ("example", "sample", "template", "dist")

# Places no session may read, whatever the repo. Home-relative; the owner adds more in board.toml [guard] protected
# and per team (`protected = [...]` in the team file); VCCPM passes those, its own private state and the other teams'
# repos in VCCPM_PROTECTED. The session's own workspace, repos and kit come in VCCPM_READ_OK.
HOME_PROTECTED = [
    ".ssh", ".gnupg", ".aws", ".azure", ".config/gcloud", ".kube", ".docker", ".oci", ".terraform.d", ".vault-token",
    ".config/gh", ".config/hub", ".config/glab-cli", ".git-credentials", ".netrc", ".npmrc", ".pypirc", ".pgpass",
    ".my.cnf", ".password-store", ".config/op", ".local/share/keyrings", ".config/rclone",
    ".bash_history", ".zsh_history", ".zhistory", ".python_history", ".node_repl_history", ".psql_history",
    ".mysql_history", ".sqlite_history", ".lesshst", ".viminfo", ".local/share/fish/fish_history",
    ".bashrc", ".bash_profile", ".profile", ".zshrc", ".zshenv", ".zprofile", ".zlogin", ".config/fish",
    ".claude", ".claude.json", ".claude-accounts", ".vccpm-accounts", ".codex", ".gemini",
    ".mozilla", ".thunderbird", ".config/google-chrome", ".config/chromium", ".config/BraveSoftware",
    "Library/Keychains", "Library/Messages", "Library/Mail", "Library/Cookies", "Library/Safari", "Library/Accounts",
    "Library/Containers", "Library/Group Containers", "Library/Application Support/com.apple.TCC",
    "Library/Application Support/Google", "Library/Application Support/Firefox",
    "Library/Application Support/BraveSoftware", "Library/Application Support/Microsoft Edge",
    "Library/Application Support/Claude", "Library/Application Support/Slack", "Library/Application Support/AddressBook",
    "Library/Calendars",
]
USER_HOME = os.path.realpath(os.environ.get("VCCPM_USER_HOME") or os.path.expanduser("~"))
try:
    EXTRA_PROTECTED = [str(x) for x in json.loads(os.environ.get("VCCPM_PROTECTED") or "[]")]
except ValueError:
    EXTRA_PROTECTED = []
READ_OK = [os.path.realpath(x) for x in (os.environ.get("VCCPM_READ_OK") or "").split(os.pathsep) if x]
READ_OK_GLOBS = [x for x in (os.environ.get("VCCPM_READ_OK_GLOBS") or "").split(os.pathsep) if x]


def _is_path_entry(x):
    return x.startswith(("~", "/", "$HOME", "${HOME}"))


def _expand(p):
    p = p.strip().strip("\"'`")
    p = re.sub(r"^\$\{?HOME\}?(?=/|$)", "~", p)
    return USER_HOME + p[1:] if p == "~" or p.startswith("~/") else os.path.expanduser(p)


PROTECTED_ROOTS = sorted({os.path.realpath(os.path.join(USER_HOME, x)) for x in HOME_PROTECTED}
                         | {os.path.realpath(_expand(x)) for x in EXTRA_PROTECTED if _is_path_entry(x)})
PATTERNS = [x for x in EXTRA_PROTECTED if not _is_path_entry(x)]


def _under(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def pattern_hit(path):
    """A name / glob / dir/sub pattern from the config matching consecutive components of the path."""
    import fnmatch
    parts = [x.lower() for x in re.split(r"[\\/]+", path) if x]
    for pat in PATTERNS:
        segs = [x.lower() for x in pat.strip("/").split("/") if x]
        for i in range(len(parts) - len(segs) + 1):
            if segs and all(fnmatch.fnmatchcase(parts[i + j], segs[j]) for j in range(len(segs))):
                return pat
    return None


def set_patterns(patterns):
    """For VCCPM itself (workspace seeding): the same name patterns the sessions get."""
    PATTERNS[:] = [x for x in patterns if not _is_path_entry(x)]


def sensitive(path_like: str) -> bool:
    p = path_like.strip().strip("\"'")
    if not p:
        return False
    low = re.split(r"[\\/]", p)[-1].lower()
    if low.endswith(SENSITIVE_SUFFIX) or low in SENSITIVE_NAMES:
        return True
    if low == ".env" or (low.startswith(".env.") and not low.endswith(ENV_OK)):
        return True
    return bool(pattern_hit(p))


def _readable(cand):
    """True when the session's own folders (or an allowed glob) are a closer match than any protected root."""
    import fnmatch
    root = max((r for r in PROTECTED_ROOTS if _under(cand, r)), key=len, default="")
    if not root:
        return True
    ok = max((r for r in READ_OK if _under(cand, r)), key=len, default="")
    return len(ok) >= len(root) or any(fnmatch.fnmatchcase(cand, g) for g in READ_OK_GLOBS)


def protected(piece, cwd=None, search=False, shell=False):
    """Why a path may not be read (None = fine). search=True: also refuse a folder that CONTAINS protected data,
    because a recursive search or copy of it would read that data too. shell=True: the piece is a word of a command,
    so name patterns only count when it is a real path (`grep Personal notes.md` is fine)."""
    raw = _expand(piece)
    if not raw or "\n" in raw:
        return None
    base = cwd or os.getcwd()
    hit = pattern_hit(raw)
    if hit and (not shell or os.path.lexists(os.path.join(base, raw))):
        return f"'{piece}' matches the protected pattern '{hit}'"
    try:
        cands = {os.path.abspath(os.path.join(base, raw)), os.path.realpath(os.path.join(base, raw))}
    except (OSError, ValueError):
        return None
    for cand in cands:
        if not _readable(cand):
            return f"'{piece}' is in a protected location"
        if pattern_hit(cand) and os.path.lexists(cand) and not any(_under(r, cand) for r in READ_OK):
            return f"'{piece}' resolves into a protected location"
        if search and os.path.isdir(cand):
            inside = [r for r in PROTECTED_ROOTS if _under(r, cand) and r != cand and not _readable(r)]
            if inside:
                return f"'{piece}' contains protected data ({inside[0]}); search or copy a narrower folder"
    rel = os.path.normpath(raw)          # `cd ~ && cat .kube/config`: a home path written relative to a home cwd
    if not os.path.isabs(rel) and not os.path.lexists(os.path.join(base, rel)):
        for r in HOME_PROTECTED:
            if rel == r or rel.startswith(r + "/"):
                return f"'{piece}' looks like the protected ~/{r}"
    return None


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


DEP_NAMES = ("node_modules", ".venv", "venv")
GLOBAL_INSTALL = re.compile(r"\b(npm|pnpm)\b[^;&|]*\s(-g|--global|--location[= ]global)\b|\byarn\s+global\b"
                            r"|\bpip3?\b[^;&|]*\s(--user|--break-system-packages|--target|--prefix)\b")
LOCK_ONLY = re.compile(r"\b(npm|pnpm)\s+(i|install|add|update|upgrade|uninstall|remove|rm)\b[^;&|]*\s--(package-)?lock(file)?-only\b")
CREASE_PIP = re.compile(r"(^|[\s;&|(/])(\.venv|venv)/bin/(pip3?|python3?(\s+-m\s+pip))\b")


def _outside(path, root):
    real = os.path.realpath(path)
    return real != root and not real.startswith(root + os.sep)


def _dep_link(d, root):
    """`d`'s dependency dir that still points into the owner's repo: a link, or a folder of links (one per package)."""
    for x in DEP_NAMES:
        p = os.path.join(d, x)
        if os.path.islink(p):
            return p
        if os.path.isdir(p):
            try:
                if any(e.is_symlink() and _outside(e.path, root) for e in os.scandir(p)):
                    return p
            except OSError:
                pass
    return None


def linked_deps(cwd):
    """The dependency dir (in cwd or a parent up to the crease root) still linked from the owner's repo, or None."""
    if not SCOPE or not cwd:
        return None
    root = os.path.realpath(SCOPE)
    d = os.path.abspath(cwd)
    while True:
        hit = _dep_link(d, root)
        if hit:
            return hit
        if os.path.realpath(d) == root or d == os.path.dirname(d) or not os.path.realpath(d).startswith(root):
            return None
        d = os.path.dirname(d)


def own_deps_hint(link, cwd):
    rel = os.path.relpath(link, cwd or ".")
    py = os.path.basename(link) != "node_modules"
    first = (f"`rm {rel}` if it is a link, `rm -r {rel}` if it is a folder of links (never with a trailing slash)")
    redo = ("`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` (or your project's install)" if py
            else "`npm ci --ignore-scripts --no-audit --no-fund --prefer-offline` (`npm install …` when there is no "
                 "package-lock.json)")
    return (f"{rel} is linked from the owner's repo, so installing into it would change their repo. To add or "
            f"upgrade a package, give this workspace its own copy first: {first}, then {redo}, then run your "
            "install (e.g. `npm install <pkg>@<version> --save-exact --ignore-scripts`). The owner's repo is never "
            "touched; they sync their installs when they approve. Lockfile-only updates (`--package-lock-only`) "
            "work without this")


def deletes_through_link(cmd, cwd):
    """An rm (or find -delete) whose target path passes through a link that leaves the crease: `rm -r node_modules/`
    or `rm -r node_modules/*` on a linked node_modules would delete the owner's installed packages."""
    if not SCOPE:
        return None
    root = os.path.realpath(SCOPE)
    crease = {root, os.path.normpath(os.path.abspath(SCOPE))}
    base = cwd or SCOPE
    for seg in re.split(r"&&|\|\||[;|&\n]", cmd):
        try:
            toks = shlex.split(seg, posix=True)
        except ValueError:
            toks = seg.split()
        if not toks:
            continue
        if toks[0] == "cd" and len(toks) > 1:            # follow `cd DIR && rm …`
            base = toks[1] if os.path.isabs(toks[1]) else os.path.join(base, toks[1])
            continue
        if not (toks[0] == "rm" or (toks[0] == "find" and "-delete" in toks)):
            continue
        for t in toks[1:]:
            if not t or t.startswith("-") or (toks[0] == "find" and not t.startswith((".", "/", "~")) and "/" not in t
                                             and not os.path.exists(os.path.join(base, t))):
                continue
            p = t if os.path.isabs(t) else os.path.join(base, t)
            lex = os.path.normpath(os.path.abspath(p))
            if not any(lex == r or lex.startswith(r + os.sep) for r in crease):
                continue                             # outside the crease: other rules decide
            head, tail = os.path.split(p.rstrip("/"))
            real = os.path.realpath(p) if p.endswith("/") else os.path.join(os.path.realpath(head or "/"), tail)
            if real != root and not real.startswith(root + os.sep):
                return t
    return None


# The same laws for every engine: tool and event names differ per CLI.
SHELL_TOOLS = {"Bash", "run_shell_command", "shell", "exec_command", "local_shell"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "write_file", "replace", "apply_patch", "edit"}
SEARCH_TOOLS = {"Grep", "Glob", "LS", "glob", "search_file_content", "list_directory", "grep_search"}
SEARCHERS = re.compile(r"(^|[\s;&|(/])(grep|egrep|fgrep|rg|ag|ack|find|fd|tar|zip|7z|rsync|cp|ditto|du|tree|ls\s+-[a-zA-Z]*R)\b")
HOME_REF = re.compile(r"(?:(?<![\w.~-])~|\$HOME|\$\{HOME\}|" + re.escape(USER_HOME) + r")(?=/|$|[\s'\"`;|&)])"
                      r"(?:/[^\s'\"`;|&()<>,]*)?")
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
        if INSTALL.search(cmd):
            if GLOBAL_INSTALL.search(cmd):
                deny_retry("install into this workspace only: no global or user-wide installs (-g, --user, "
                           "--prefix, --target)")
            if re.search(r"\bpip3?\s+install\b", cmd) and not CREASE_PIP.search(cmd):
                deny_retry("run pip through this workspace's own venv: `.venv/bin/pip install …` (create it with "
                           "`python3 -m venv .venv` after removing a linked .venv with plain `rm .venv`)")
            link = None if LOCK_ONLY.search(cmd) else linked_deps(INP.get("cwd"))
            if link:
                deny_retry(own_deps_hint(link, INP.get("cwd")))
        if branch_switch(cmd, INP.get("cwd")):
            deny("fielders stay on their assigned branch")
        try:
            toks = shlex.split(cmd, posix=True)
        except ValueError:
            toks = cmd.split()
        bad = deletes_through_link(cmd, INP.get("cwd"))
        if bad:
            deny_retry(f"'{bad}' would delete through a link into the owner's repo. Remove a linked dependency dir "
                       "with plain `rm <dir>` (no trailing slash, no glob inside it)")
        cwd = INP.get("cwd")
        search = bool(SEARCHERS.search(cmd))
        for t in toks:                         # only real files count — a key named "x.pem" in text is fine
            for piece in re.split(r"[=:,]", t):
                if sensitive(piece) and existing(piece, cwd):
                    deny(f"'{piece}' is a protected secret file")
                why = protected(piece, cwd, search, shell=True) if piece.strip() and not piece.startswith("-") else None
                if why:
                    deny(why)
        for m in HOME_REF.finditer(cmd):       # ~/… or $HOME/… inside quoted code (python -c, node -e …)
            why = protected(m.group(0), cwd, search, shell=True)
            if why:
                deny(why)
        return
    paths = tool_paths(ti)
    if TOOL == "Glob" and ti.get("pattern"):
        paths.append(ti["pattern"])
    if TOOL in ("Glob", "glob") and ti.get("pattern") and ti.get("path"):
        paths.append(os.path.join(str(ti["path"]), str(ti["pattern"])))
    for p in paths:
        if sensitive(p):
            deny(f"'{p}' is a protected secret file")
        why = protected(p, INP.get("cwd"), search=TOOL in SEARCH_TOOLS)
        if why:
            deny(why)
    if TOOL in SEARCH_TOOLS and not paths:  # a search with no path runs in the session's cwd
        why = protected(INP.get("cwd") or ".", INP.get("cwd"), search=True)
        if why:
            deny(why)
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
