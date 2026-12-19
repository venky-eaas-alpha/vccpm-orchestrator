"""Third Man — deterministic checks on a fielder's change (no LLM, no subscription usage).

For every package the change touches (nearest dir with package.json / pyproject.toml / go.mod …) it runs
the package's own test / typecheck / lint commands twice: on the task's baseline (the repo as it was,
including your uncommitted work) and on the fielder's result. Only NEW failures count, so a repo that is
already red does not block — and a fielder cannot hide a regression among known failures.

Commands come from the team file when configured, otherwise they are detected:

    [[repos]]
    key = "app"
    checks_auto = true                       # default; false = only the commands below
    [repos.checks]                           # package dir (relative to the task dir) → commands
    "." = ["npm run typecheck", "npm test -- --maxWorkers=2"]
    "ui/portal/frontend" = ["npm run typecheck"]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

MARKERS = ("package.json", "pyproject.toml", "pytest.ini", "setup.py", "setup.cfg", "go.mod")
DEP_DIRS = ("node_modules", ".venv", "venv")
SKIP_PARTS = {"node_modules", ".venv", "venv", ".git", "dist", "build", "target", ".next", "__pycache__"}
OUT_TAIL = 3500


# ── which packages and commands ────────────────────────────────────────────────────────────────
def package_roots(wd: Path, changed: list[str]) -> list[str]:
    """Nearest package root (relative to wd, '.' for wd itself) of every changed file."""
    roots = set()
    for f in changed:
        p = (wd / f).parent
        while True:
            if any((p / m).exists() for m in MARKERS):
                roots.add(os.path.relpath(p, wd))
                break
            if p == wd or wd not in p.parents:
                break
            p = p.parent
    return sorted(roots)


def _python(pkg: Path, wd: Path) -> str | None:
    for base in [pkg, *[q for q in pkg.parents if q == wd or wd in q.parents]]:
        for v in (".venv", "venv"):
            py = base / v / "bin" / "python"
            if py.exists():
                return str(py)
    return None


def detect(wd: Path, rel: str) -> list[dict]:
    """The package's own checks. Each: {name, cmd, env} — cmd is a shell string run in the package dir."""
    pkg = wd / rel
    out = []
    pj = pkg / "package.json"
    if pj.exists():
        try:
            s = json.loads(pj.read_text()).get("scripts") or {}
        except (OSError, ValueError):
            s = {}
        if not (pkg / "node_modules").exists():
            return [{"name": "deps", "cmd": "", "skip": "node_modules missing — install deps in your repo to enable checks"}]
        for key in ("typecheck", "type-check", "tsc"):
            if key in s:
                out.append({"name": "typecheck", "cmd": f"npm run --silent {key}"})
                break
        else:
            if (pkg / "tsconfig.json").exists() and (pkg / "node_modules" / ".bin" / "tsc").exists() \
                    and not re.search(r"\btsc\b", s.get("build", "")):
                out.append({"name": "typecheck", "cmd": "npx --no-install tsc --noEmit"})
            elif re.search(r"\btsc\b", s.get("build", "")) and "--noEmit" not in s.get("build", ""):
                out.append({"name": "typecheck", "cmd": "npx --no-install tsc --noEmit -p ."})
        if "lint" in s:
            out.append({"name": "lint", "cmd": "npm run --silent lint"})
        test = s.get("test", "")
        if test and "no test specified" not in test:
            if re.search(r"\b(jest|vitest)\b", test) and not re.search(r"--watch\b", test):
                out.append({"name": "test", "cmd": "npm test --silent -- --maxWorkers=2"})
            elif not re.search(r"--watch\b", test):
                out.append({"name": "test", "cmd": "npm test --silent"})
    elif any((pkg / m).exists() for m in ("pyproject.toml", "pytest.ini", "setup.py", "setup.cfg")):
        py = _python(pkg, wd)
        has_tests = (pkg / "tests").is_dir() or (pkg / "test").is_dir() or any(pkg.glob("test_*.py"))
        if py and has_tests:
            src = ":".join(str(x) for x in (pkg / "src", pkg) if x.exists())
            out.append({"name": "test", "cmd": f'"{py}" -m pytest -q -rfE -p no:cacheprovider',
                        "env": {"PYTHONPATH": src}})
        elif has_tests:
            out.append({"name": "test", "cmd": "", "skip": "no .venv found — create one in your repo to enable pytest"})
    elif (pkg / "go.mod").exists():
        out += [{"name": "vet", "cmd": "go vet ./..."}, {"name": "test", "cmd": "go test ./..."}]
    return out


def plan(repo: dict, wd: Path, changed: list[str]) -> list[dict]:
    """[{pkg, name, cmd, env, skip}] for the packages this change touches."""
    conf = repo.get("checks") or {}
    auto = repo.get("checks_auto", True)
    items = []
    for rel in package_roots(wd, changed):
        if rel in conf:
            items += [{"pkg": rel, "name": f"check{i + 1}", "cmd": c} for i, c in enumerate(conf[rel])]
        elif auto:
            items += [{"pkg": rel, **c} for c in detect(wd, rel)]
    return items


# ── running and comparing ──────────────────────────────────────────────────────────────────────
ID_PATTERNS = [
    re.compile(r"^\s*FAIL\s+(\S+\.(?:[jt]sx?|mjs|cjs))", re.M),                 # jest / vitest file
    re.compile(r"^\s*●\s+(.+?)\s*$", re.M),                                     # jest test name
    re.compile(r"^\s*(?:×|✗)\s+(.+?)(?:\s+\d+ms)?\s*$", re.M),                  # vitest test
    re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.M),                             # pytest -rfE
    re.compile(r"^--- FAIL: (\S+)", re.M),                                      # go test
    re.compile(r"^(\S+?\.tsx?)\(\d+,\d+\): error (TS\d+: .+)$", re.M),          # tsc
    re.compile(r"^(\S+?\.go):\d+:\d+: (.+)$", re.M),                            # go vet
]
ESLINT_FILE = re.compile(r"^(/\S+\.(?:[jt]sx?|vue|mjs|cjs))$")
ESLINT_MSG = re.compile(r"^\s+\d+:\d+\s+error\s+(.+?)\s{2,}(\S+)\s*$")


def failure_ids(out: str, wd: str) -> set[str]:
    ids = set()
    for rx in ID_PATTERNS:
        for m in rx.finditer(out):
            ids.add(" ".join(g for g in m.groups() if g).replace(wd, ""))
    cur = None
    for line in out.splitlines():                                                # eslint stylish
        m = ESLINT_FILE.match(line)
        if m:
            cur = m.group(1).replace(wd, "")
            continue
        m = ESLINT_MSG.match(line)
        if m and cur:
            ids.add(f"{cur} {m.group(2)} {m.group(1)}")
    return ids


def run(items: list[dict], wd: Path, timeout_min: int = 10, nice: int = 10, env: dict | None = None) -> list[dict]:
    """env: the base environment (VCCPM passes the session one, without secrets: tests run the fielder's code)."""
    base = dict(os.environ if env is None else env)
    res = []
    for it in items:
        if not it.get("cmd"):
            res.append({**it, "ok": None, "ids": [], "tail": it.get("skip", "")})
            continue
        cenv = {**base, "CI": "1", "FORCE_COLOR": "0", "NO_COLOR": "1"}
        for k, v in (it.get("env") or {}).items():
            cenv[k] = f"{v}:{cenv[k]}" if k == "PYTHONPATH" and cenv.get(k) else v
        cmd = f"nice -n {nice} sh -c {sh_quote(it['cmd'])}" if nice else it["cmd"]
        try:
            r = subprocess.run(cmd, shell=True, cwd=wd / it["pkg"], env=cenv, capture_output=True, text=True,
                               timeout=timeout_min * 60)
            out, code = (r.stdout or "") + (r.stderr or ""), r.returncode
        except subprocess.TimeoutExpired as e:
            out, code = f"{(e.stdout or b'')[-OUT_TAIL:]!r}\nTIMED OUT after {timeout_min} min", 124
        res.append({**it, "ok": code == 0, "code": code, "ids": sorted(failure_ids(out, str(wd)))[:200],
                    "tail": out[-OUT_TAIL:]})
    return res


def sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def compare(base: list[dict], after: list[dict]) -> dict:
    """Regressions = a check that passed before and fails now, or new failure ids in a check that already failed."""
    key = lambda r: (r["pkg"], r["name"], r["cmd"])  # noqa: E731
    before = {key(r): r for r in base}
    regressions, fixed, unchanged_red, passed, skipped = [], [], [], [], []
    for r in after:
        b = before.get(key(r))
        label = f"{r['pkg']}: {r['cmd'] or r['name']}"
        if r["ok"] is None:
            skipped.append(f"{label} ({r['tail']})")
            continue
        if r["ok"]:
            (fixed if b and b.get("ok") is False else passed).append(label)
            continue
        if not b or b.get("ok") is None or b.get("ok"):
            regressions.append({**_key(r), "check": label, "new": r["ids"][:30], "tail": r["tail"]})
            continue
        new = sorted(set(r["ids"]) - set(b.get("ids") or []))
        if new:
            regressions.append({**_key(r), "check": label, "new": new[:30], "tail": r["tail"]})
        else:
            unchanged_red.append(label)
    return {"regressions": regressions, "fixed": fixed, "already_failing": unchanged_red,
            "passed": passed, "skipped": skipped}


def _key(r: dict) -> dict:
    return {"pkg": r["pkg"], "name": r["name"], "cmd": r["cmd"]}


def confirm(cmp: dict, base_again: list[dict], after_again: list[dict]) -> dict:
    """Keep only the regressions that hold up when their checks run once more on both sides.
    A new failure that also fails on the original code is pre-existing; one that passes when the change runs
    again is flaky. Neither is the fielder's doing. Checks without parsed failure ids are judged by pass/fail."""
    key = lambda r: (r["pkg"], r["name"], r["cmd"])  # noqa: E731
    base2, after2 = {key(r): r for r in base_again}, {key(r): r for r in after_again}
    kept, pre, flaky = [], list(cmp.get("pre_existing", [])), list(cmp.get("flaky", []))
    for g in cmp.get("regressions", []):
        b, a = base2.get(key(g)), after2.get(key(g))
        if b is None or a is None:                      # not re-run: keep as it was
            kept.append(g)
            continue
        if a.get("ok"):                                 # the change passes this time: flaky
            flaky.append(g["check"])
            continue
        if not g["new"]:                                # pass/fail only
            if b.get("ok") is False:
                pre.append(g["check"])
            else:
                kept.append(g)
            continue
        on_base = set(b.get("ids") or []) if b.get("ok") is False else set()
        again = set(a.get("ids") or [])
        new = []
        for x in g["new"]:
            if x in on_base:
                pre.append(f"{g['check']}: {x}")
            elif again and x not in again:
                flaky.append(f"{g['check']}: {x}")
            else:
                new.append(x)
        if new:
            kept.append({**g, "new": new, "tail": a.get("tail") or g["tail"]})
    return {**cmp, "regressions": kept, "pre_existing": pre, "flaky": flaky}


def summary(cmp: dict) -> str:
    parts = []
    if cmp.get("regressions"):
        parts.append(f"{len(cmp['regressions'])} NEW failure(s)")
    aside = len(cmp.get("pre_existing") or []) + len(cmp.get("flaky") or [])
    if aside:
        parts.append(f"{aside} set aside on a re-run (flaky, or failing on the original code too)")
    for k, label in (("passed", "passed"), ("fixed", "now passing"), ("already_failing", "already failing before"),
                     ("skipped", "skipped")):
        if cmp.get(k):
            parts.append(f"{len(cmp[k])} {label}")
    return ", ".join(parts) or "no checks for the changed packages"


def feedback(cmp: dict) -> str:
    """What the fielder gets back when its change broke something."""
    lines = []
    for r in cmp.get("regressions", []):
        lines.append(f"- {r['check']}")
        if r["new"]:
            lines += [f"    new failure: {x}" for x in r["new"][:15]]
        lines.append("    output (tail):\n" + "\n".join("      " + x for x in r["tail"][-2000:].splitlines()))
    return "\n".join(lines)


def link_deps(src: Path, dest: Path, max_depth: int = 4) -> list[str]:
    """Make the crease runnable: link node_modules / .venv from your local repo into the matching dirs of the
    crease (read-only use; the umpire blocks installs into them). Returns the linked paths."""
    linked = []
    src = Path(src)
    for root, dirs, _files in os.walk(src):
        rel = os.path.relpath(root, src)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        for d in DEP_DIRS:
            if d in dirs:
                target = dest / rel / d
                if (dest / rel).is_dir() and not target.exists() and not target.is_symlink():
                    target.symlink_to(Path(root) / d)
                    linked.append(os.path.normpath(os.path.join(rel, d)))
        dirs[:] = [x for x in dirs if x not in SKIP_PARTS and not x.startswith(".")] if depth < max_depth else []
    return linked


def _links_out(d: Path, root: Path) -> bool:
    """A dependency dir made of links into another repo (one link per package, the per-entry layout)."""
    try:
        for e in os.scandir(d):
            if e.is_symlink():
                real = os.path.realpath(e.path)
                if real != str(root) and not real.startswith(str(root) + os.sep):
                    return True
    except OSError:
        pass
    return False


def private_deps(wd: Path, max_depth: int = 4) -> list[str]:
    """Dependency dirs the fielder installed in the crease itself (a real dir, not a link and not a folder of
    links into your repo), e.g. after upgrading a package. Relative paths."""
    wd = Path(wd)
    root = Path(os.path.realpath(wd))
    found = []
    for cur, dirs, _files in os.walk(wd):
        rel = os.path.relpath(cur, wd)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        for d in DEP_DIRS:
            p = Path(cur) / d
            if d in dirs and not p.is_symlink() and not _links_out(p, root):
                found.append(os.path.normpath(os.path.join(rel, d)))
        dirs[:] = [x for x in dirs if x not in SKIP_PARTS and not x.startswith(".")] if depth < max_depth else []
    return found
