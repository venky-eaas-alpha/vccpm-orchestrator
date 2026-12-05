"""Coach — VCCPM's learning loop.

Every innings leaves evidence of what went wrong: Short Leg findings, umpire denials, owner
rejections and notes, retries, maidens, timeouts, DRS verdicts, and lessons the fielders report
themselves. The Coach (an LLM session, run from vccpm.py) distils that evidence into a short,
curated list of lessons per team. Every captain brief, fielder prompt and Short Leg review then
carries the lessons that apply to it, so the same mistake is not made twice.

This module is the data side: harvesting signals, applying the Coach's decisions, choosing which
lessons go into which prompt, and rendering library/<team>/lessons.md. No LLM calls here.
"""
import json
from datetime import datetime
from pathlib import Path

from scorebook import connect, log_event, now

HOME = Path(__file__).resolve().parent
LIBRARY = HOME / "library"
POSITIONS = ("cover", "slip", "wicketkeeper", "deep", "gully", "proposal")
ROLE_GROUPS = ("captain", "fielder", "shortleg", "squareleg", "all", *POSITIONS)
KINDS = ("security", "quality", "process", "tooling", "domain")
MAX_NEW = 20   # new lessons accepted per coaching session
SERIES = "*"   # project value for lessons that apply to every team
SIGNAL_EVENTS = ("check_retry", "umpire_deny", "rejected", "owner_note", "fielder_lesson", "retired_hurt",
                 "approve_stale", "drs")


# ── reading lessons ─────────────────────────────────────────────────────────
def _roles(row):
    return {r.strip() for r in (row["roles"] or "").split(",") if r.strip()}


def _applies(row, role):
    rs = _roles(row)
    return "all" in rs or role in rs or (role in POSITIONS and "fielder" in rs)


def active(project, statuses=("active",)):
    q = (f"select * from lessons where project in (?, ?) and status in ({','.join('?' * len(statuses))})"
         " order by (source='owner') desc, hits + 2*repeats desc, coalesce(last_seen, created) desc")
    with connect() as con:
        return [dict(r) for r in con.execute(q, (project, SERIES, *statuses))]


def lessons_for(project, role, repo=None, limit=10):
    """The prompt block for one session: lessons for this team (and series-wide) that fit the role/repo."""
    rows = [r for r in active(project) if _applies(r, role)
            and (not repo or not r["repo"] or r["repo"] == repo)][:limit]
    if not rows:
        return ""
    with connect() as con:
        con.executemany("update lessons set served=coalesce(served,0)+1 where id=?", [(r["id"],) for r in rows])
    lines = [f"- [L{r['id']}]{' (' + r['repo'] + ')' if r['repo'] and not repo else ''} {r['text']}" for r in rows]
    head = {"captain": "Fold the relevant ones into each brief's acceptance criteria.",
            "shortleg": "Check these known recurring issues first. Do not re-raise items marked as false positives.",
            "squareleg": "Check the recurring mistakes these name first; an unaddressed one is at least major."
            }.get(role, "Follow them. Repeating a mistake that has a lesson is tracked and reported to the owner.")
    return ("\n\nLESSONS FROM EARLIER INNINGS (learned from this team's past mistakes and owner feedback). "
            + head + "\n" + "\n".join(lines) + "\n")


# ── harvesting new evidence ─────────────────────────────────────────────────
def last_run(project):
    with connect() as con:
        r = con.execute("select max(ts) from events where project=? and kind='coach'", (project,)).fetchone()
    return r[0] or "1970-01-01"


def harvest(project, since=None):
    """Every signal since the Coach last ran for this team. Each carries an id the Coach cites as evidence."""
    since = since or last_run(project)
    sig = []
    with connect() as con:
        for f in con.execute(
                "select f.*, t.repo, t.position, t.title as task_title from findings f left join tasks t on t.id=f.task_id "
                "where f.project=? and f.created>? and f.severity in ('critical','high','medium','low','blocking','major') "
                "order by f.id limit 80", (project, since)):
            sig.append({"id": f"F{f['id']}", "type": "squareleg_issue" if f["kind"] == "quality" else "shortleg_finding", "severity": f["severity"],
                        "title": f["title"], "file": f["file"], "detail": (f["detail"] or "")[:300],
                        "status": f["status"], "task": f["task_id"], "repo": f["repo"], "fielder": f["position"]})
        for e in con.execute(
                f"select e.*, t.repo, t.title as task_title from events e left join tasks t on t.id=e.task_id "
                f"where e.project=? and e.ts>? and e.kind in ({','.join('?' * len(SIGNAL_EVENTS))}) order by e.id limit 120",
                (project, since, *SIGNAL_EVENTS)):
            sig.append({"id": f"E{e['id']}", "type": e["kind"], "role": e["role"], "task": e["task_id"],
                        "repo": e["repo"], "task_title": (e["task_title"] or "")[:100], "detail": (e["detail"] or "")[:400]})
        for t in con.execute(
                "select * from tasks where project=? and updated>? and (attempts>1 or status in "
                "('maiden','blocked','retired_hurt','needs_fix','blocked_security','stale'))", (project, since)):
            rep = {}
            try:
                rep = json.loads(t["report"] or "{}")
            except json.JSONDecodeError:
                pass
            sig.append({"id": f"T:{t['id']}", "type": "task_trouble", "status": t["status"], "attempts": t["attempts"],
                        "repo": t["repo"], "fielder": t["position"], "title": t["title"][:120],
                        "summary": str(rep.get("summary") or rep.get("blocker") or rep.get("rejected") or "")[:300],
                        "tests": str(rep.get("tests") or "")[:200]})
    return sig


# ── applying the Coach's decisions ──────────────────────────────────────────
def _clean_roles(roles):
    roles = roles if isinstance(roles, list) else str(roles or "").split(",")
    roles = [r.strip().lower() for r in roles if r.strip().lower() in ROLE_GROUPS]
    return ",".join(roles) or "fielder"


def _ids(ev):
    return {x.strip() for x in (ev or "").split(",") if x.strip()}


def apply(project, decision, valid_ids, auto_activate=True):
    """Apply the Coach's JSON. Returns (added, reinforced, retired, escalations)."""
    added, reinforced, retired, escalations = [], [], [], []
    ts = now()
    by_id = {r["id"]: r for r in active(project, ("active", "proposed"))}
    with connect() as con:
        for n in decision.get("new", [])[:MAX_NEW]:
            text = (n.get("text") or "").strip()
            if not text:
                continue
            ev = [x for x in n.get("evidence", []) if x in valid_ids]
            scope = SERIES if n.get("scope") == "series" else project
            kind = n.get("kind") if n.get("kind") in KINDS else "quality"
            cur = con.execute(
                "insert into lessons(project,repo,roles,text,kind,source,evidence,hits,status,created,updated,last_seen)"
                " values(?,?,?,?,?,?,?,?,?,?,?,?)",
                (scope, (n.get("repo") or "").strip(), _clean_roles(n.get("roles")), text[:600], kind, "coach",
                 ",".join(ev), max(1, len(ev)), "active" if auto_activate else "proposed", ts, ts, ts))
            added.append(cur.lastrowid)
        for r in decision.get("reinforce", []):
            row = by_id.get(r.get("id"))
            if not row:
                continue
            new = [x for x in r.get("evidence", []) if x in valid_ids and x not in _ids(row["evidence"])]
            if not new:
                continue
            # evidence arriving after the lesson was already being served = the mistake was repeated
            rep = len(new) if row["status"] == "active" and (row.get("served") or 0) > 0 else 0
            ev = ",".join(sorted(_ids(row["evidence"]) | set(new)))[-1500:]
            con.execute("update lessons set evidence=?, hits=hits+?, repeats=repeats+?, last_seen=?, updated=? where id=?",
                        (ev, len(new), rep, ts, ts, row["id"]))
            reinforced.append(row["id"])
            if rep and (row["repeats"] or 0) < 3 <= (row["repeats"] or 0) + rep:
                escalations.append({**row, "repeats": (row["repeats"] or 0) + rep})
        for u in decision.get("update", []):
            row = by_id.get(u.get("id"))
            if row and row["source"] != "owner" and (u.get("text") or "").strip():
                con.execute("update lessons set text=?, roles=coalesce(?,roles), updated=? where id=?",
                            (u["text"].strip()[:600], _clean_roles(u["roles"]) if u.get("roles") else None, ts, row["id"]))
        for r in decision.get("retire", []):
            row = by_id.get(r.get("id"))
            if row and row["source"] != "owner":   # owner lessons are only retired by the owner
                con.execute("update lessons set status='retired', retired_reason=?, updated=? where id=?",
                            ((r.get("reason") or "coach")[:300], ts, row["id"]))
                retired.append(row["id"])
    return added, reinforced, retired, escalations


def add(project, text, roles="fielder", repo="", kind="process", source="owner"):
    ts = now()
    with connect() as con:
        cur = con.execute("insert into lessons(project,repo,roles,text,kind,source,evidence,hits,status,created,updated,last_seen)"
                          " values(?,?,?,?,?,?,?,?,?,?,?,?)",
                          (project, repo or "", _clean_roles(roles), text.strip()[:600], kind if kind in KINDS else "process",
                           source, "", 1, "active", ts, ts, ts))
        return cur.lastrowid


def set_status(lid, status, reason=""):
    with connect() as con:
        row = con.execute("select * from lessons where id=?", (lid,)).fetchone()
        if not row:
            return None
        con.execute("update lessons set status=?, retired_reason=?, updated=? where id=?", (status, reason, now(), lid))
        return dict(row)


def record_fielder_lessons(project, tid, role, items):
    for x in (items or [])[:5]:
        if isinstance(x, str) and x.strip():
            log_event(project, tid, role, None, "fielder_lesson", x.strip()[:400])


# ── the human-readable view ─────────────────────────────────────────────────
def render(project, team_name):
    rows = active(project, ("active", "proposed"))
    with connect() as con:
        retired = [dict(r) for r in con.execute(
            "select * from lessons where project=? and status='retired' order by updated desc limit 15", (project,))]
        runs = con.execute("select count(*), max(ts) from events where project=? and kind='coach'", (project,)).fetchone()
    lib = LIBRARY / project
    lib.mkdir(parents=True, exist_ok=True)

    def table(rs):
        out = ["| # | For | Repo | Lesson | Kind | Seen | Repeats | Source |", "|---|---|---|---|---|---|---|---|"]
        for r in rs:
            out.append(f"| L{r['id']}{' (proposed)' if r['status'] == 'proposed' else ''} | {r['roles']} | {r['repo'] or 'any'} "
                       f"| {r['text'].replace('|', '/').replace(chr(10), ' ')} | {r['kind']} | {r['hits']} "
                       f"| {'**' + str(r['repeats']) + '**' if r['repeats'] else 0} | "
                       f"{'series' if r['project'] == SERIES else r['source']} |")
        return "\n".join(out)
    team = [r for r in rows if r["project"] == project]
    series = [r for r in rows if r["project"] == SERIES]
    doc = [f"# {team_name} — lessons learned",
           f"_As of {datetime.now():%Y-%m-%d %H:%M} · VCCPM Coach · {runs[0]} coaching session(s)_\n",
           "Every captain brief, fielder prompt and Short Leg review on this team carries the lessons below that fit it. "
           "**Repeats** counts mistakes made again after the lesson was already in the prompts. At 3, the owner is alerted. "
           "Manage them with `vccpm lessons list|add|retire|approve`, and teach the Coach with `vccpm feedback <task> \"…\"`.\n",
           f"## Team lessons ({len(team)})\n", table(team) if team else "_None yet._",
           f"\n## Series-wide lessons ({len(series)})\n", table(series) if series else "_None yet._"]
    if retired:
        doc += ["\n## Recently retired\n"] + [f"- L{r['id']}: {r['text']} — _{r['retired_reason'] or ''}_" for r in retired]
    (lib / "lessons.md").write_text("\n".join(doc) + "\n", encoding="utf-8")
    return lib / "lessons.md"
