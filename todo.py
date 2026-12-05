"""TODO.md reader/writer.

Understands this TODO.md convention:
  - [ ] **Title** (Owner: —) — notes            under a heading containing P0/P1/P2
Markers: [ ] pending · [~] in progress · [!] blocked · [?] proposed · [x] done
Optional inline (Repo: <subdir>) for umbrella folders.
Task IDs are stable hashes of repo-key + normalized title (no markers written).
"""
import hashlib
import re
import threading
from pathlib import Path

CHECK = re.compile(r"^(\s*)- \[([ xX~!?])\] (.+)$")
HEAD = re.compile(r"^(#{1,6})\s+(.*)$")
OWNER = re.compile(r"\s*\(Owner:\s*([^)]*)\)")
REPO = re.compile(r"\(Repo:\s*([^)]*)\)")
PRIO = re.compile(r"\bP([0-2])\b")
BOLD = re.compile(r"\*\*(.+?)\*\*")
STATUS = {" ": "pending", "x": "done", "X": "done", "~": "in_progress", "!": "blocked", "?": "proposed"}
MARK = {"pending": " ", "done": "x", "in_progress": "~", "blocked": "!", "proposed": "?"}
_locks = {}
_glock = threading.Lock()

TEMPLATE = """# TODO — {name}

Pending work for **{name}** ({project}). Maintained by you and by VCCPM
(cricket-style Claude Code agent orchestration).

## How to use this doc

- One task per line: `- [ ] **Short title** (Owner: —) — notes` under a priority heading.
- Umbrella folders: add `(Repo: <sub-repo dir>)` so the captain knows where to bat.
- **Markers:** `[ ]` pending · `[~]` in progress · `[!]` blocked (wicket) · `[?]` proposed · `[x]` done
- **Owner:** `—` unclaimed · `vccpm/<position>` claimed by a fielder · your name if you're on it.
- **Priority:** `P0` blocking/urgent, `P1` important, `P2` nice-to-have.

---

## P0 — Urgent

## P1 — Important

## P2 — Nice to have

## Done
"""


def _lock(path):
    with _glock:
        return _locks.setdefault(str(path), threading.Lock())


def norm(s):
    s = re.sub(r"[`*_~\[\]]", "", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def title_of(text):
    m = BOLD.search(text)
    if m:
        t = m.group(1)
    else:
        t = re.split(r"\s+[—–]\s+|\s+-\s+", text, maxsplit=1)[0]
    t = OWNER.sub("", REPO.sub("", t))
    return t.strip().rstrip(":").strip()


def task_id(prefix, repo_key, title):
    h = hashlib.sha1(f"{repo_key}|{norm(title)}".encode()).hexdigest()[:6]
    return f"{prefix}-{h}"


def parse(path, prefix, repo_key):
    path = Path(path)
    if not path.exists():
        return []
    tasks, prio, heading, fenced, seen = [], "P2", "", False, {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        h = HEAD.match(line)
        if h:
            heading = h.group(2)
            if len(h.group(1)) <= 2:
                m = PRIO.search(heading)
                prio = f"P{m.group(1)}" if m else "P2"
            else:
                m = PRIO.search(heading)
                if m:
                    prio = f"P{m.group(1)}"
            continue
        c = CHECK.match(line)
        if not c:
            continue
        text = c.group(3)
        title = title_of(text)
        if not title:
            continue
        owner = OWNER.search(text)
        repo = REPO.search(text)
        lp = PRIO.search(text)
        tid = task_id(prefix, repo_key, title)
        seen[tid] = seen.get(tid, 0) + 1
        if seen[tid] > 1:                      # same title twice → TID-2, TID-3 …
            tid = f"{tid}-{seen[tid]}"
        tasks.append({
            "id": tid,
            "title": title,
            "todo_status": STATUS[c.group(2)],
            "owner": owner.group(1).strip() if owner else "",
            "subrepo": repo.group(1).strip() if repo else "",
            "priority": f"P{lp.group(1)}" if lp and lp.start() < 12 else prio,
            "heading": heading,
            "line": n,
            "text": text[:400],
        })
    return tasks


def update(path, prefix, repo_key, tid, status=None, owner=None):
    """Flip the checkbox / owner of one task line. Returns True if found."""
    path = Path(path)
    with _lock(path):
        hit = next((t for t in parse(path, prefix, repo_key) if t["id"] == tid), None)
        if not hit:
            return False
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        i = hit["line"] - 1
        line = lines[i]
        indent, mark, text = CHECK.match(line.rstrip("\n")).groups()
        if status:
            mark = MARK[status]
        if owner is not None:
            if OWNER.search(text):
                text = OWNER.sub(f" (Owner: {owner})", text, count=1)
            else:
                b = BOLD.search(text)
                at = b.end() if b else len(re.split(r"\s+[—–]\s+", text, maxsplit=1)[0])
                text = f"{text[:at]} (Owner: {owner}){text[at:]}"
        nl = "\n" if line.endswith("\n") else ""
        lines[i] = f"{indent}- [{mark}] {text}{nl}"
        path.write_text("".join(lines), encoding="utf-8")
        return True


def append(path, title, priority="P1", note="", subrepo=""):
    """Add a new pending task under the matching priority heading."""
    path = Path(path)
    with _lock(path):
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        repo = f" (Repo: {subrepo})" if subrepo else ""
        entry = f"- [ ] **{title}**{repo} (Owner: —){' — ' + note if note else ''}\n"
        at = None
        for i, line in enumerate(lines):
            h = HEAD.match(line)
            if h and len(h.group(1)) == 2 and priority in h.group(2):
                at = i + 1
                while at < len(lines) and not HEAD.match(lines[at]):
                    at += 1
                while at > i + 1 and not lines[at - 1].strip():
                    at -= 1
                break
        if at is None:
            lines += ["\n", f"## {priority}\n", "\n"]
            at = len(lines)
        if at > 0 and HEAD.match(lines[at - 1]):
            entry = "\n" + entry
        lines.insert(at, entry)
        path.write_text("".join(lines), encoding="utf-8")
