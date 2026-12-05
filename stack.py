"""Team stack profiles — what each team actually runs, read from its repos.

Used by the A2A intake (a2a.py) so outside agents (e.g. AI Tech Radar's vulnerability
monitor) can tell whether a finding touches a team BEFORE handing it over.

Read-only: walks each team repo, parses dependency/infra manifests, and adds the
Analyst's architecture/devops summaries. Cached in library/<team>/stack.json.

Parsed: go.mod · package.json · requirements*.txt · pyproject.toml · pom.xml ·
build.gradle(.kts) · Chart.yaml · values*.yaml / k8s manifests / docker-compose (images) ·
Dockerfile* (base images) · *.tf (providers, modules, resource types) ·
.github/workflows (actions) · CI files.
"""
from __future__ import annotations

import json
import os
import re
import tomllib
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(__file__).resolve().parent
LIB = HOME / "library"
MAX_AGE_H = 12
EXCL = {".git", "node_modules", ".venv", "venv", "vendor", "dist", "build", "target", ".next", "__pycache__",
        "reference-codebases", ".terraform", "coverage", ".gradle", ".idea", ".pytest_cache", "site-packages"}
K8S_DIRS = {"k8s", "kubernetes", "manifests", "deploy", "deployment", "helm", "charts", "argocd", "gitops", "kustomize"}
MAX_FILES = 60000

_IMG = re.compile(r"""^[ \t]*-?[ \t]*image:[ \t]*["']?([a-z0-9][\w.\-/:@]+)""", re.I | re.M)
_REPO_TAG = re.compile(r"""repository:\s*["']?([a-z0-9][\w.\-/]+)["']?\s*\n\s*(?:pullPolicy:.*\n\s*)?tag:\s*["']?([\w.\-]+)""", re.I)
_FROM = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?([^\s]+)", re.I | re.M)
_GRADLE = re.compile(r"""["']([\w.\-]+):([\w.\-]+):([\w.\-+${}]+)["']""")
_GRADLE_PLUGIN = re.compile(r"""id\s*\(?\s*["']([\w.\-]+)["']\s*\)?\s*version\s*["']([\w.\-]+)["']""")
_POM_DEP = re.compile(r"<(dependency|parent|plugin)>(.*?)</\1>", re.S)
_TAG = lambda t, s: (re.search(rf"<{t}>\s*([^<]+?)\s*</{t}>", s) or [None, ""])[1]  # noqa: E731
_TF_PROV = re.compile(r"""(\w+)\s*=\s*\{[^{}]*?source\s*=\s*"([^"]+)"[^{}]*?(?:version\s*=\s*"([^"]+)")?[^{}]*\}""", re.S)
_TF_RES = re.compile(r"""^\s*(?:resource|data)\s+"([a-z0-9_]+)\"""", re.M)
_TF_MOD = re.compile(r"""source\s*=\s*"([^"]+)"(?:\s*\n\s*version\s*=\s*"([^"]+)")?""")
_USES = re.compile(r"""uses:\s*["']?([\w.\-]+/[\w.\-/]+)@([\w.\-]+)""")
_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)(?:\[[^\]]*\])?\s*([<>=!~^][^;#\s]*)?", re.M)


def _norm_pip(n):
    return re.sub(r"[-_.]+", "-", n).lower()


class Acc:
    def __init__(self, repo_key, root, mode):
        self.repo, self.root, self.mode = repo_key, root, mode
        self.items = []          # (eco, name, version, relpath)
        self.tf_resources, self.ci, self.k8s = set(), set(), False

    def add(self, eco, name, version, path):
        name = (name or "").strip()
        if name and len(name) < 200:
            self.items.append((eco, name, (version or "").strip()[:60], str(path.relative_to(self.root))))


def _image(acc, ref, path):
    ref = ref.strip().strip("'\"")
    if not ref or "$" in ref or ref.lower() == "scratch":
        return
    ref = ref.split("@")[0]
    name, _, tag = ref.rpartition(":") if ":" in ref.split("/")[-1] else (ref, "", "")
    acc.add("container", name or ref, tag, path)


def _parse(acc: Acc, f: Path):
    n = f.name
    try:
        if n == "go.mod":
            t = f.read_text(errors="ignore")
            gv = re.search(r"^go\s+([\d.]+)", t, re.M)
            if gv:
                acc.add("runtime", "go", gv.group(1), f)
            for m in re.finditer(r"^\s*(?:require\s+)?([\w.\-]+\.[a-z]{2,}/[\w.\-/]+)\s+(v[\w.\-+]+)", t, re.M):
                acc.add("go", m.group(1), m.group(2), f)
        elif n == "package.json":
            j = json.loads(f.read_text(errors="ignore") or "{}")
            for sect in ("dependencies", "devDependencies", "peerDependencies"):
                for k, v in (j.get(sect) or {}).items():
                    if isinstance(v, str) and not v.startswith(("file:", "workspace:", "link:")):
                        acc.add("npm", k, v, f)
            eng = (j.get("engines") or {}).get("node")
            if eng:
                acc.add("runtime", "node", eng, f)
        elif n.startswith("requirements") and n.endswith(".txt"):
            for m in _REQ.finditer(f.read_text(errors="ignore")):
                if not m.group(1).startswith(("-", "#")):
                    acc.add("pip", _norm_pip(m.group(1)), m.group(2) or "", f)
        elif n == "pyproject.toml":
            d = tomllib.loads(f.read_text(errors="ignore"))
            for dep in (d.get("project") or {}).get("dependencies", []):
                m = _REQ.match(dep)
                if m:
                    acc.add("pip", _norm_pip(m.group(1)), m.group(2) or "", f)
            for k, v in ((d.get("tool") or {}).get("poetry") or {}).get("dependencies", {}).items():
                if k != "python":
                    acc.add("pip", _norm_pip(k), v if isinstance(v, str) else (v or {}).get("version", ""), f)
        elif n == "pom.xml":
            t = f.read_text(errors="ignore")
            for m in _POM_DEP.finditer(t):
                g, a, v = _TAG("groupId", m.group(2)), _TAG("artifactId", m.group(2)), _TAG("version", m.group(2))
                if g and a:
                    acc.add("maven", f"{g}:{a}", v, f)
        elif n.startswith("build.gradle"):
            t = f.read_text(errors="ignore")
            for m in _GRADLE.finditer(t):
                acc.add("maven", f"{m.group(1)}:{m.group(2)}", m.group(3), f)
            for m in _GRADLE_PLUGIN.finditer(t):
                acc.add("gradle-plugin", m.group(1), m.group(2), f)
        elif n == "Chart.yaml":
            acc.k8s = True
            t = f.read_text(errors="ignore")
            av = re.search(r"^appVersion:\s*[\"']?([\w.\-]+)", t, re.M)
            nm = re.search(r"^name:\s*[\"']?([\w.\-]+)", t, re.M)
            if nm:
                acc.add("helm-chart", nm.group(1), av.group(1) if av else "", f)
            for m in re.finditer(r"-\s*name:\s*[\"']?([\w.\-]+)[\"']?\s*\n(?:\s+\w+:.*\n)*?\s+version:\s*[\"']?([\w.\-~^*<>= ]+)", t):
                acc.add("helm", m.group(1), m.group(2), f)
        elif n.startswith("Dockerfile") or n.endswith(".Dockerfile") or n == "Containerfile":
            for m in _FROM.finditer(f.read_text(errors="ignore")):
                _image(acc, m.group(1), f)
        elif n.endswith(".tf"):
            t = f.read_text(errors="ignore")
            for m in _TF_PROV.finditer(t):
                if "/" in m.group(2):
                    acc.add("terraform-provider", m.group(2).lower(), m.group(3) or "", f)
            acc.tf_resources.update(_TF_RES.findall(t))
            for m in _TF_MOD.finditer(t):
                src = m.group(1)
                if not src.startswith((".", "/")):
                    acc.add("terraform-module", src, m.group(2) or "", f)
        elif n.endswith((".yaml", ".yml")):
            t = f.read_text(errors="ignore")[:400000]
            if ".github/workflows" in str(f):
                acc.ci.add("github-actions")
                for m in _USES.finditer(t):
                    acc.add("actions", m.group(1), m.group(2), f)
                return
            if re.search(r"^kind:\s*(Deployment|StatefulSet|DaemonSet|CronJob|Ingress|Service)\b", t, re.M):
                acc.k8s = True
            for m in _IMG.finditer(t):
                _image(acc, m.group(1), f)
            for m in _REPO_TAG.finditer(t):
                acc.add("container", m.group(1), m.group(2), f)
    except (OSError, ValueError, tomllib.TOMLDecodeError, json.JSONDecodeError):
        pass


def _wanted(f: Path, parts) -> bool:
    n = f.name
    if n in ("go.mod", "package.json", "pyproject.toml", "pom.xml", "Chart.yaml", "Containerfile") \
            or n.startswith(("Dockerfile", "build.gradle", "requirements")) or n.endswith((".tf", ".Dockerfile")):
        return True
    if n.endswith((".yaml", ".yml")):
        return (n.startswith(("values", "docker-compose", "compose")) or ".github" in parts
                or bool(K8S_DIRS & {p.lower() for p in parts}))
    return False


def scan_repo(key, root: Path, mode) -> Acc:
    acc = Acc(key, root, mode)
    count = 0
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in EXCL and not d.startswith(".") or d in (".github",)]
        rel_parts = Path(dirpath).relative_to(root).parts
        for fn in files:
            count += 1
            if count > MAX_FILES:
                return acc
            if fn in ("Jenkinsfile", "bitbucket-pipelines.yml", ".gitlab-ci.yml", "azure-pipelines.yml", "buildspec.yml"):
                acc.ci.add(fn.split(".")[0].lower())
            f = Path(dirpath) / fn
            if _wanted(f, rel_parts):
                _parse(acc, f)
    return acc


def _summary(team_key) -> str:
    out = []
    for doc in ("architecture.md", "devops.md"):
        p = LIB / team_key / doc
        if not p.exists():
            continue
        t = p.read_text(errors="ignore")
        m = re.search(r"\*\*Summary\.\*\*(.+?)(?:\n---|\n## )", t, re.S) or re.search(r"## Summary\s*\n(.+?)(?:\n## )", t, re.S)
        if m:
            out.append(re.sub(r"\s+", " ", m.group(1)).strip()[:1600])
    return "\n".join(out)


def build(b, p) -> dict:
    comps, resources, ci, k8s, repos = {}, set(), set(), False, []
    for r in p["repos"]:
        repos.append({"key": r["key"], "mode": r["mode"], "primary": bool(r.get("primary")),
                      "todo_writable": r["todo_writable"], "backlog": r["backlog"]})
        if not r["path"].exists():
            continue
        acc = scan_repo(r["key"], r["path"], r["mode"])
        resources |= acc.tf_resources
        ci |= acc.ci
        k8s = k8s or acc.k8s
        for eco, name, ver, rel in acc.items:
            c = comps.setdefault((eco, name.lower() if eco != "maven" else name), {"eco": eco, "name": name, "versions": [], "where": []})
            if ver and ver not in c["versions"] and len(c["versions"]) < 8:
                c["versions"].append(ver)
            loc = f"{r['key']}:{rel}"
            if len(c["where"]) < 4 and loc not in c["where"]:
                c["where"].append(loc)
    provs = {c["name"].split("/")[-1] for c in comps.values() if c["eco"] == "terraform-provider"}
    prefixes = {x.split("_")[0] for x in resources}
    clouds = sorted({"aws" if "aws" in provs | prefixes else "", "azure" if {"azurerm", "azuread"} & (provs | prefixes) else "",
                     "gcp" if "google" in provs | prefixes else ""} - {""})
    platforms = set()
    if k8s or "kubernetes" in provs or "helm" in provs:
        platforms.add("kubernetes")
    if any(x.startswith("aws_eks") for x in resources) or any("eks" in c["name"] for c in comps.values() if c["eco"] == "terraform-module"):
        platforms.add("eks")
    if "azurerm_kubernetes_cluster" in resources:
        platforms.add("aks")
    if "google_container_cluster" in resources:
        platforms.add("gke")
    eco_counts = {}
    for c in comps.values():
        eco_counts[c["eco"]] = eco_counts.get(c["eco"], 0) + 1
    return {"team": p["key"], "name": p["name"], "repos": repos, "clouds": clouds, "platforms": sorted(platforms),
            "ci": sorted(ci), "ecosystems": eco_counts, "terraform_resource_types": sorted(resources)[:600],
            "components": sorted(comps.values(), key=lambda c: (c["eco"], c["name"].lower())),
            "summary": _summary(p["key"]), "security_focus": (p.get("security_focus") or "").strip(),
            "generated": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def profile(b, p, refresh=False) -> dict:
    cache = LIB / p["key"] / "stack.json"
    if cache.exists() and not refresh:
        try:
            d = json.loads(cache.read_text())
            age = datetime.now(timezone.utc) - datetime.fromisoformat(d["generated"])
            if age.total_seconds() < MAX_AGE_H * 3600:
                return d
        except (ValueError, KeyError):
            pass
    d = build(b, p)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(d, indent=1))
    return d
