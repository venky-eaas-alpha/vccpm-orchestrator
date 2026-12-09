"""VCCPM Dugout — API + installable web app for your phone.

Binds 127.0.0.1 only. Reach it from your phone through `tailscale serve` (tailnet-only HTTPS).
Every /api call except pairing needs a paired-device bearer token.
"""
import hashlib
import json
import os
import pty
import re
import select
import subprocess
import sys
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import vccpm
from scorebook import connect, log_event, now

STATIC = vccpm.HOME / "dugout"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".webmanifest": "application/manifest+json",
         ".png": "image/png", ".svg": "image/svg+xml"}
KIND = {"planned": "plan", "review_held": "held", "stale": "stale", "proposed": "proposal", "ready": "ready", "needs_fix": "high", "checks_held": "env", "blocked_security": "critical",
        "blocked": "wicket", "retired_hurt": "retired", "maiden": "maiden"}
ACTIONS = {"stale": ["refresh", "reject"], "held": ["resume", "reject"], "plan": ["go", "hold", "reject"], "proposal": ["confirm", "reject"], "ready": ["approve", "reject"],
           "high": ["fix", "recheck", "approve", "drs", "reject"], "env": ["recheck", "reject"], "critical": ["fix", "drs", "reject"],
           "wicket": ["retry", "reject"], "retired": ["retry", "reject"], "maiden": ["retry", "reject"]}
JOBS = {}
FAILS = {"n": 0}


def h(x):
    return hashlib.sha256(x.encode()).hexdigest()


# ── pairing ─────────────────────────────────────────────────────────────────
def new_pair_code():
    code = f"{secrets.randbelow(10**6):06d}"
    exp = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    with connect() as con:
        con.execute("delete from pair_codes where expires < ?", (now(),))
        con.execute("insert into pair_codes(code_hash, expires) values(?,?)", (h(code), exp))
    return code


def pair(code, name):
    with connect() as con:
        row = con.execute("select * from pair_codes where code_hash=? and expires>? and attempts<5",
                          (h(code or ""), now())).fetchone()
        if not row:
            con.execute("update pair_codes set attempts=attempts+1")
            return None
        con.execute("delete from pair_codes where code_hash=?", (row["code_hash"],))
        token = secrets.token_urlsafe(32)
        con.execute("insert into devices(name, token_hash, created, last_seen) values(?,?,?,?)",
                    ((name or "phone")[:40], h(token), now(), now()))
    log_event(None, None, "dugout", None, "paired", name or "phone")
    return token


def device_for(token):
    if not token:
        return None
    with connect() as con:
        row = con.execute("select * from devices where token_hash=?", (h(token),)).fetchone()
        if row:
            con.execute("update devices set last_seen=? where id=?", (now(), row["id"]))
    return dict(row) if row else None


# ── data for the app ────────────────────────────────────────────────────────
def team_names():
    return {k: t["name"] for k, t in vccpm.board()["projects"].items()}


def inbox():
    names = team_names()
    with connect() as con:
        rows = [dict(r) for r in con.execute(
            f"select * from tasks where status in ({','.join('?' * len(KIND))}) order by updated desc", tuple(KIND))]
        sev = {}
        for f in con.execute("select task_id, severity, count(*) n from findings "
                             "where status in ('open','upheld','inconclusive') group by task_id, severity"):
            sev.setdefault(f["task_id"], {})[f["severity"]] = f["n"]
    items = []
    for t in rows:
        if t["project"] not in names:
            continue
        kind = KIND[t["status"]]
        items.append({"id": t["id"], "team": t["project"], "team_name": names[t["project"]], "title": t["title"],
                      "priority": t["priority"], "status": t["status"], "kind": kind, "repo": t["repo"],
                      "position": t["position"], "updated": t["updated"], "findings": sev.get(t["id"], {}),
                      "actions": ACTIONS[kind]})
    order = {"stale": 1, "critical": 0, "ready": 1, "proposal": 2, "held": 3, "plan": 3, "env": 3, "high": 4, "wicket": 5, "retired": 6, "maiden": 7}
    items.sort(key=lambda x: (order[x["kind"]], x["priority"]))
    return items


def task_detail(tid):
    t = vccpm.get_task(tid)
    b = vccpm.board()
    p = vccpm.project(b, t["project"])
    r = vccpm.repo_of(p, t["repo"])
    out = {k: t[k] for k in ("id", "project", "repo", "subrepo", "title", "priority", "position", "status",
                             "branch", "brief", "updated", "attempts")}
    out["team_name"] = p["name"]
    out["kind"] = KIND.get(t["status"], t["status"])
    out["actions"] = ACTIONS.get(out["kind"], [])
    out["repo_mode"] = r["mode"]
    out["confirm_first"] = r["confirm_before_change"]
    for k in ("proposal", "report"):
        try:
            out[k] = json.loads(t[k]) if t.get(k) else None
        except json.JSONDecodeError:
            out[k] = {"text": t[k]}
    seed = json.loads(t.get("seed") or "{}")
    out["wip"] = {"changed": len(seed.get("files", [])), "untracked": len(seed.get("untracked", []))}
    out["diffstat"], out["diff"] = "", ""
    if t.get("workdir") and Path(t["workdir"]).exists():
        out["diffstat"] = vccpm.crease_diff(t)
        d = vccpm.crease_diff(t, stat=False)
        out["diff"] = d[:150_000] + ("\n… (truncated)" if len(d) > 150_000 else "")
    out["docs"] = []
    if t.get("workdir") and Path(t["workdir"]).exists():
        names = [l.split("|")[0].strip() for l in out["diffstat"].splitlines() if "|" in l]
        for n in [x for x in names if x.lower().endswith(".md") and not x.endswith("TODO.md")][:4]:
            f = Path(t["workdir"]) / n
            if f.is_file() and f.stat().st_size < 400_000:
                out["docs"].append({"path": n, "content": f.read_text(errors="replace")})
    with connect() as con:
        incon = [dict(x) for x in con.execute("select * from findings where task_id=? and status='inconclusive'", (t["id"],))]
    out["findings"] = vccpm.open_findings(t["id"]) + incon
    chk = json.loads(t.get("checks") or "{}")
    cmp = chk.get("compare") or {}
    out["checks"] = {"summary": chk.get("summary", ""), "round": chk.get("round", 0),
                     "regressions": [{"check": r["check"], "new": r.get("new", [])[:10]} for r in cmp.get("regressions", [])],
                     "already_failing": cmp.get("already_failing", []), "skipped": cmp.get("skipped", [])}
    return out


def live():
    """What is happening on the field right now, per team."""
    b = vccpm.board()
    since = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat()
    with connect() as con:
        ev = [dict(r) for r in con.execute("select * from events where ts>? order by id", (since,))]
        tasks = [dict(r) for r in con.execute("select id, project, title, position, repo, status, updated from tasks")]
    title = {t["id"]: t["title"] for t in tasks}
    # open sessions = over_start with no later stop/end for the same team+task+role
    open_s = {}
    for e in ev:
        k = (e["project"], e["task_id"] or "", e["role"])
        if e["kind"] == "over_start":
            m = re.search(r"account=(\S+)", e["detail"] or "")
            open_s[k] = {"team": e["project"], "task": e["task_id"], "role": e["role"], "started": e["ts"],
                         "balls": 0, "last": None, "last_ts": e["ts"], "account": m.group(1) if m else None}
        elif k in open_s:
            # a session ends when VCCPM sees the process exit (over_end). Claude Code's Stop hook also fires
            # mid-session (sub-agents, background work), so "stop" alone no longer hides a running session.
            if e["kind"] in ("over_end", "retired_hurt", "error", "stalled"):
                open_s.pop(k, None)
            elif e["kind"] in ("ball", "umpire_deny"):
                open_s[k]["balls"] += 1
                open_s[k]["last"] = ("✋ " if e["kind"] == "umpire_deny" else "") + (e["detail"] or "")[:140]
                open_s[k]["last_ts"] = e["ts"]
    # a process that died without an over_end (crash, reboot, or one started before over_end existed) drops off
    # after the longest session time limit
    limit = max(int(b["vccpm"].get(k, 45)) for k in ("fielder_timeout_min", "reviewer_timeout_min", "captain_timeout_min")) * 1.5
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=limit)).isoformat()
    with connect() as con:     # every finished session has an overs row with its end time, old ones included
        ended = [dict(r) for r in con.execute("select project, coalesce(task_id,'') t, role, ended from overs where ended>?",
                                              (since,))]
    def finished(x):
        return any(o["project"] == x["team"] and o["t"] == (x["task"] or "") and o["role"] == x["role"]
                   and (o["ended"] or "") >= x["started"] for o in ended)
    sessions = [x for x in open_s.values() if x["started"] >= cutoff and not finished(x)]
    for x in sessions:
        x["title"] = title.get(x["task"] or "", "")
    # tasks "batting" with no AI session open right now: say what they are waiting on, and flag ones gone quiet
    stall = int(b["vccpm"].get("stall_minutes", 30))
    busy = {x["task"] for x in sessions if x["task"]}
    phase_kinds = ("slot_wait", "slot_acquired", "clash_wait", "checks_start", "checks", "check_retry", "medium_round",
                   "over_start", "stop", "review", "go", "dugout_go", "dugout_fix", "refresh")
    between = []
    for row in tasks:
        if row["status"] != "in_progress" or row["id"] in busy:
            continue
        mine = [e for e in ev if e["task_id"] == row["id"] and e["kind"] in phase_kinds]
        last = mine[-1] if mine else None
        kind = last["kind"] if last else ""
        if kind == "slot_wait":
            what = "⏳ queued for a fielder slot (" + (last["detail"] or "") + ")"
        elif kind == "clash_wait":
            what = "⏳ waiting so it doesn't clash: " + (last["detail"] or "")
        elif kind == "checks_start":
            what = "🧤 Third Man running tests / typecheck / lint (" + (last["detail"] or "") + ")"
        else:
            what = "between steps"
        ts = (last or {}).get("ts") or row["updated"] or now()
        age_min = (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds() / 60
        waiting = kind in ("slot_wait", "clash_wait")
        between.append({"team": row["project"], "task": row["id"], "title": row["title"], "what": what, "since": ts,
                        "stuck": (not waiting) and age_min > stall,
                        "hint": "no activity for a while: the job may have stopped. Open the task and tap Fix or "
                                "Refresh, or run `vccpm umpire --fix`" if (not waiting) and age_min > stall else ""})
    teams = []
    for key, t in b["projects"].items():
        counts = {}
        for row in tasks:
            if row["project"] == key:
                counts[row["status"]] = counts.get(row["status"], 0) + 1
        notes = [e["detail"] for e in ev if e["project"] == key and e["kind"] == "captains_notes"][-1:]
        teams.append({"key": key, "name": t["name"], "account": vccpm.project(b, key)["account"], "counts": counts,
                      "sessions": [x for x in sessions if x["team"] == key],
                      "between": [x for x in between if x["team"] == key],
                      "captains_notes": notes[0] if notes else "",
                      "recent": [{"id": r["id"], "title": r["title"], "status": r["status"], "position": r["position"],
                                  "updated": r["updated"]} for r in sorted(
                          (r for r in tasks if r["project"] == key and r["status"] not in ("pending", "done", "retired")),
                          key=lambda r: r["updated"] or "", reverse=True)[:8]]})
    feed = [{"ts": e["ts"], "team": e["project"], "task": e["task_id"], "role": e["role"], "kind": e["kind"],
             "detail": (e["detail"] or "")[:160]} for e in ev
            if e["kind"] in ("over_start", "over_end", "umpire_deny", "notify", "retired_hurt", "error", "stalled",
                             "captains_notes", "approved", "rejected")][-40:][::-1]
    return {"teams": teams, "feed": feed, "usage": vccpm.usage_rows(),
            "stop_at": vccpm.usage_cfg(b)["stop_at"], "at": now()}


# ── accounts: status, team switching, remote sign-in ────────────────────────
_LOGGED = {}


def logged_in(account, fresh=False):
    hit = _LOGGED.get(account)
    if hit and not fresh and time.time() - hit[1] < 300:
        return hit[0]
    b = vccpm.board()
    v = vccpm.account_identity(b, account, max_age=0 if fresh else 300)[0]
    _LOGGED[account] = (v, time.time())
    return v


def account_list():
    b = vccpm.board()
    use = {}
    for u in vccpm.usage_rows():
        use.setdefault(u["account"], {})[u["window"]] = u
    teams = {}
    for k in b["projects"]:
        p = vccpm.project(b, k)
        teams.setdefault(p["account"], []).append(k)
    out = []
    for name, acc in b["accounts"].items():
        w = use.get(name, {})
        okid, signed_as = vccpm.account_identity(b, name)
        out.append({"name": name, "label": acc.get("label", name), "engine": vccpm.engines.engine_of(acc),
                    "logged_in": logged_in(name),
                    "identity_ok": okid, "signed_in_as": signed_as, "expected": acc.get("email", ""),
                    "five_hour": (w.get("five_hour") or {}).get("utilization"), "weekly": (w.get("seven_day") or {}).get("utilization"),
                    "resets": (w.get("five_hour") or {}).get("resets_at"), "teams": teams.get(name, [])})
    return out


def holds():
    """Teams whose current account is at/over the stop threshold — Dugout pops up a chooser for these."""
    b = vccpm.board()
    stop = vccpm.usage_cfg(b)["stop_at"]
    t_now = time.time()
    rows = vccpm.usage_rows()
    out = []
    for k in b["projects"]:
        p = vccpm.project(b, k)
        bad = [r for r in rows if r["account"] == p["account"] and (not r["resets_at"] or r["resets_at"] > t_now)
               and ((r["utilization"] or 0) >= stop or (r["status"] or "allowed") not in ("allowed", "allowed_warning"))]
        if not bad:
            continue
        r = max(bad, key=lambda x: x["utilization"] or 0)
        w = vccpm.held_work(k)
        held = w["go"] + w["review"]
        out.append({"auto_resume": k in vccpm.auto_resume_teams(), "team": k, "team_name": p["name"], "account": p["account"], "home_account": p["home_account"],
                    "window": r["window"], "utilization": r["utilization"], "resets_at": r["resets_at"], "held": held})
    return out


def held_ids(key):
    with connect() as con:
        return [x["id"] for x in con.execute(
            "select t.id from tasks t where t.project=? and t.status='planned' and exists(select 1 from events e "
            "where e.task_id=t.id and e.kind='stalled')", (key,))]


def switch_team(key, account, resume):
    vccpm.set_team_account(key, account, "dugout")
    w = vccpm.held_work(key)
    return spawn(f"resume {key} on {account}", ["resume", key]) if resume and (w["go"] or w["review"]) else None


_LAST_PROBE = {}


def probe_all(force=False):
    b = vccpm.board()
    mins = vccpm.usage_cfg(b)["refresh_minutes"] or 0
    now_ts = time.time()
    rows = vccpm.usage_rows()
    for acc in b["accounts"]:
        mine = [r for r in rows if r["account"] == acc]
        reset_passed = any(r["resets_at"] and r["resets_at"] < now_ts for r in mine)
        due = force or not mine or reset_passed or (mins and now_ts - _LAST_PROBE.get(acc, 0) >= mins * 60)
        if due:
            _LAST_PROBE[acc] = now_ts
            try:
                vccpm.probe_account(b, acc)
            except BaseException as e:          # never let one bad probe end the loop
                log_event(None, None, "dugout", None, "probe_error", f"{acc}: {type(e).__name__}: {e}"[:300])


def usage_refresher():
    """Checks every minute: probes each account every `refresh_minutes`, and right after any window resets."""
    while True:
        try:
            probe_all()
        except BaseException as e:
            log_event(None, None, "dugout", None, "probe_error", f"{type(e).__name__}: {e}"[:300])
        time.sleep(60)


def resume_scheduler():
    """Every 5 minutes: resume held teams after a reset, and flag finished tasks that went out of date."""
    while True:
        try:
            vccpm.check_stale()
        except Exception as e:
            log_event(None, None, "dugout", None, "stale_error", str(e)[:300])
        try:
            b = vccpm.board()
            for key in vccpm.auto_resume_teams():
                if key not in b["projects"]:
                    vccpm.set_auto_resume(key, False)
                    continue
                p = vccpm.project(b, key)
                ok, _ = vccpm.usage_guard(b, p["account"])
                if not ok:
                    continue
                w = vccpm.held_work(key)
                vccpm.set_auto_resume(key, False)
                if w["go"] or w["review"]:
                    spawn(f"auto-resume {key}", ["resume", key])
                    vccpm.notify("Resumed after reset", f"{p['name']}: {len(w['go'])} task(s) and {len(w['review'])} "
                                 f"review(s) continue on {p['account']}", key, None, mobile=True, kind="resumed",
                                 body=f"{key}: resumed after the limit reset")
        except Exception as e:
            log_event(None, None, "dugout", None, "resume_error", str(e)[:300])
        time.sleep(300)


LOGINS = {}
ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]")


def start_login(name, label=None, email=None, open_browser=False):
    b = vccpm.board()
    name = name.lower().strip()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,30}", name):
        raise ValueError("account name: lowercase letters, digits, - or _ (e.g. personal2)")
    if name not in b["accounts"]:
        vccpm.account_add(name, None, label or f"{name} subscription")
        b = vccpm.board()
        if email:   # remember who this profile must be, so later manual logins can't swap it
            with open(vccpm.HOME / "board.toml", "a", encoding="utf-8") as f:
                f.write(f'# expected identity for {name}\n')
            txt = (vccpm.HOME / "board.toml").read_text(encoding="utf-8")
            txt = txt.replace(f"[accounts.{name}]\n", f"[accounts.{name}]\nemail      = {json.dumps(email.lower())}\n", 1)
            (vccpm.HOME / "board.toml").write_text(txt, encoding="utf-8")
            b = vccpm.board()
    email = email or (b["accounts"][name].get("email") or None)
    if vccpm.api_key_account(b["accounts"][name]):
        raise ValueError(f"'{name}' uses an Anthropic API key (${b['accounts'][name]['api_key_env']}): no sign-in needed")
    if vccpm.engines.engine_of(b["accounts"][name]) != "claude":
        raise ValueError(f"'{name}' is a {vccpm.engines.engine_of(b['accounts'][name])} account — sign it in on the Mac "
                         f"with `vccpm login {name}`")
    env = vccpm.account_env(b, name)
    if not open_browser:
        env["BROWSER"] = "/usr/bin/true"
    cmd = ["claude", "auth", "login", "--claudeai"] + (["--email", email] if email else [])
    m, sl = pty.openpty()
    proc = subprocess.Popen(cmd, stdin=sl, stdout=sl, stderr=sl, env=env, start_new_session=True, close_fds=True)
    os.close(sl)
    lid = uuid.uuid4().hex[:10]
    L = {"id": lid, "account": name, "status": "starting", "url": None, "proc": proc, "fd": m, "buf": "", "started": time.time()}
    LOGINS[lid] = L

    def reader():
        while proc.poll() is None and time.time() - L["started"] < 900:
            r, _, _ = select.select([m], [], [], 0.5)
            if r:
                try:
                    L["buf"] = (L["buf"] + os.read(m, 4096).decode(errors="replace"))[-8000:]
                except OSError:
                    break
                if not L["url"]:
                    u = re.search(r"https://claude\.ai/oauth/authorize[^\s\x07\x1b]+", ANSI.sub("", L["buf"]))
                    if u:
                        L["url"], L["status"] = u.group(0), "waiting"
        if proc.poll() is None:
            proc.kill()
            L["status"] = "expired"
        else:
            ok, who = vccpm.verify_login(vccpm.board(), name)
            _LOGGED.pop(name, None)
            L["status"] = "done" if ok else ("wrong_account" if who else "error")
            if ok:
                try:
                    vccpm.probe_account(vccpm.board(), name)
                except Exception:
                    pass
            log_event(None, None, "dugout", None, "account_login", f"{name}: {L['status']}")
        try:
            os.close(m)
        except OSError:
            pass
    threading.Thread(target=reader, daemon=True).start()
    return login_view(L)


def login_view(L):
    tail = ANSI.sub("", L["buf"]).strip().splitlines()[-3:]
    return {"id": L["id"], "account": L["account"], "status": L["status"], "url": L["url"],
            "message": " ".join(x.strip() for x in tail if x.strip() and "http" not in x)[:300]}


def submit_code(lid, code):
    L = LOGINS.get(lid)
    if not L or L["status"] not in ("waiting", "starting"):
        raise ValueError("no sign-in waiting for a code")
    code = code.strip()
    if not code or len(code) > 400 or "\n" in code:
        raise ValueError("paste the code shown after signing in")
    os.write(L["fd"], (code + "\r").encode())
    L["status"] = "verifying"
    return login_view(L)


# ── actions (run as background jobs; output captured for the app) ───────────
def start_job(label, fn):
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"id": jid, "label": label, "status": "running", "lines": [], "started": now()}

    def run():
        vccpm.SINK.lines = JOBS[jid]["lines"]
        try:
            fn()
            JOBS[jid]["status"] = "done"
        except SystemExit as e:
            JOBS[jid]["lines"].append(str(e))
            JOBS[jid]["status"] = "refused"
        except Exception as e:
            JOBS[jid]["lines"].append(f"{type(e).__name__}: {e}")
            JOBS[jid]["status"] = "error"
        finally:
            vccpm.SINK.lines = None
            JOBS[jid]["ended"] = now()
    threading.Thread(target=run, daemon=True).start()
    return JOBS[jid]


def backlog():
    b = vccpm.board()
    teams = []
    with connect() as con:
        for key in b["projects"]:
            p = vccpm.project(b, key)
            rows = [dict(r) for r in con.execute(
                "select id, priority, repo, subrepo, title, status, owner from tasks where project=? and status in "
                "('pending','planned','maiden','retired_hurt') order by priority, title", (key,))]
            teams.append({"key": key, "name": p["name"],
                          "repos": [{"key": r["key"], "mode": r["mode"], "primary": bool(r.get("primary")),
                                     "confirm_first": r["confirm_before_change"], "linked": r["backlog"] == "linked"}
                                    for r in p["repos"]],
                          "tasks": rows,
                          "done": [dict(r) for r in con.execute(
                              "select id, title, repo, status, updated from tasks where project=? and status in "
                              "('done','committed') and workdir is not null order by updated desc limit 10", (key,))]})
    return {"teams": teams, "at": now()}


def spawn(label, args):
    """Long-running work runs as its own detached process, so restarting Dugout never kills a fielder."""
    jid = uuid.uuid4().hex[:10]
    log = vccpm.HOME / "jobs" / f"{jid}.log"
    log.parent.mkdir(exist_ok=True)
    proc = subprocess.Popen([sys.executable, str(vccpm.HOME / "vccpm.py"), *args], cwd=vccpm.HOME,
                            stdout=open(log, "w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            start_new_session=True, env=os.environ.copy())
    JOBS[jid] = {"id": jid, "label": label, "status": "running", "lines": [], "started": now(),
                 "proc": proc, "log": str(log), "detached": True}
    return job_view(JOBS[jid])


def job_view(j):
    if j.get("proc"):
        rc = j["proc"].poll()
        j["status"] = "running" if rc is None else ("done" if rc == 0 else "error")
        try:
            j["lines"] = Path(j["log"]).read_text(errors="replace").splitlines()[-40:]
        except OSError:
            pass
    return {k: v for k, v in j.items() if k != "proc"}


def act(tid, body, device):
    action, opts = body.get("action"), body.get("options") or {}
    if not body.get("confirmed"):
        raise ValueError("second confirmation missing")
    t = vccpm.get_task(tid)
    log_event(t["project"], t["id"], "owner", None, f"dugout_{action}", f"device={device['name']} opts={opts}")
    if action == "confirm":
        return spawn(f"confirm {tid}", ["confirm", tid, "--yes"])
    if action == "approve":
        ask = lambda k, q: bool(opts.get(k, k == "mark_todo"))  # noqa: E731
        return start_job(f"approve {tid}", lambda: vccpm.approve_task(tid, ask, accept_high=bool(opts.get("accept_high"))))
    if action == "refresh":
        return spawn(f"refresh {tid}", ["refresh", tid])
    if action == "hold":
        return start_job(f"hold {tid}", lambda: vccpm.hold_task(tid, body.get("reason") or "held from Dugout"))
    if action == "release":
        return start_job(f"release {tid}", lambda: vccpm.release_task(tid))
    if action == "reject":
        return start_job(f"reject {tid}", lambda: vccpm.reject_task(tid, body.get("reason") or "rejected from Dugout"))
    if action == "drs":
        def drs_all():
            for f in vccpm.open_findings(tid):
                if f["severity"] in ("critical", "high", "blocking"):
                    class A:
                        finding = f["id"]
                        reason = body.get("reason")
                    vccpm.cmd_drs(A)
        return start_job(f"DRS {tid}", drs_all)
    if action == "go":
        return spawn(f"go {tid}", ["go", tid])
    if action == "resume":
        return spawn(f"review {tid}", ["review", tid])
    if action == "fix":
        return spawn(f"fix {tid}", ["fix", tid])
    if action == "recheck":
        return spawn(f"recheck {tid}", ["recheck", tid])
    if action == "retry":
        return spawn(f"retry {tid}", ["fix", tid])
    raise ValueError(f"unknown action {action}")


# ── HTTP ────────────────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    server_version = "VCCPM-Dugout"

    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store" if ctype in ("application/json", "text/html; charset=utf-8")
                         or self.path.split("?")[0] == "/sw.js" else "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 64_000:
            raise ValueError("body too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def device(self):
        auth = self.headers.get("Authorization", "")
        return device_for(auth[7:] if auth.startswith("Bearer ") else None)

    def static(self, path):
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        f = (STATIC / name).resolve()
        # is_relative_to, not a string-prefix test: "…/dugout.log" starts with "…/dugout" but is outside the app folder
        if not f.is_relative_to(STATIC.resolve()) or not f.is_file():
            return self.send(404, {"error": "not found"})
        extra = {"Service-Worker-Allowed": "/"} if name == "sw.js" else None
        self.send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"), extra)

    def do_GET(self):
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            return self.static(path)
        if path == "/api/push/key":
            import push
            return self.send(200, {"key": push.vapid()[1]})
        dev = self.device()
        if not dev:
            return self.send(401, {"error": "pair this device first"})
        try:
            if path == "/api/inbox":
                return self.send(200, {"items": inbox(), "holds": holds(), "at": now()})
            if path == "/api/accounts":
                return self.send(200, {"accounts": account_list(), "holds": holds(),
                                       "teams": [{"key": k, "name": vccpm.project(vccpm.board(), k)["name"],
                                                  "account": vccpm.project(vccpm.board(), k)["account"],
                                                  "home_account": vccpm.project(vccpm.board(), k)["home_account"]}
                                                 for k in vccpm.board()["projects"]]})
            if path.startswith("/api/accounts/login/"):
                L = LOGINS.get(path.rsplit("/", 1)[1])
                return self.send(200 if L else 404, login_view(L) if L else {"error": "no such sign-in"})
            if path == "/api/backlog":
                return self.send(200, backlog())
            if path == "/api/live":
                return self.send(200, live())
            if path == "/api/scorecard":
                return self.send(200, {"teams": vccpm.scoreboard(), "usage": vccpm.usage_rows(),
                                       "stop_at": vccpm.usage_cfg(vccpm.board())["stop_at"], "at": now()})
            if path.startswith("/api/task/"):
                return self.send(200, task_detail(path.rsplit("/", 1)[1]))
            if path.startswith("/api/job/"):
                j = JOBS.get(path.rsplit("/", 1)[1])
                return self.send(200 if j else 404, job_view(j) if j else {"error": "no such job"})
            if path == "/api/me":
                return self.send(200, {"device": dev["name"], "since": dev["created"]})
        except SystemExit as e:
            return self.send(404, {"error": str(e)})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self.body()
        except Exception as e:
            return self.send(400, {"error": str(e)})
        if path == "/api/pair":
            token = pair(str(body.get("code", "")), str(body.get("name", "")))
            if not token:
                FAILS["n"] += 1
                time.sleep(min(5, FAILS["n"]))
                return self.send(403, {"error": "wrong or expired code — run `vccpm pair` for a new one"})
            return self.send(200, {"token": token})
        dev = self.device()
        if not dev:
            return self.send(401, {"error": "pair this device first"})
        try:
            if path == "/api/push/subscribe":
                sub = body.get("subscription") or {}
                if not str(sub.get("endpoint", "")).startswith("https://"):
                    return self.send(400, {"error": "bad subscription"})
                with connect() as con:
                    con.execute("insert into push_subs(device_id, endpoint, json, created) values(?,?,?,?) "
                                "on conflict(endpoint) do update set json=excluded.json, device_id=excluded.device_id",
                                (dev["id"], sub["endpoint"], json.dumps(sub), now()))
                return self.send(200, {"ok": True})
            if path == "/api/usage/refresh":
                probe_all(force=True)
                return self.send(200, {"usage": vccpm.usage_rows(), "at": now()})
            if path == "/api/push/test":
                import push
                n = push.send_all({"title": "VCCPM · Dugout connected", "body": "Notifications are working",
                                   "kind": "test"})
                return self.send(200, {"sent": n})
            if path.startswith("/api/team/") and path.endswith("/account"):
                key = path.split("/")[3]
                if not body.get("confirmed"):
                    raise ValueError("second confirmation missing")
                acc = body.get("account") or None
                if acc and not logged_in(acc, fresh=True):
                    raise ValueError(f"{acc} is not signed in — sign it in first")
                job = switch_team(key, acc, bool(body.get("resume", True)))
                log_event(key, None, "owner", None, "dugout_account", f"device={dev['name']} → {acc or 'home'}")
                return self.send(200, {"ok": True, "team": key, "account": vccpm.project(vccpm.board(), key)["account"],
                                       "job": job})
            if path.startswith("/api/team/") and path.endswith("/wait"):
                key = path.split("/")[3]
                vccpm.set_auto_resume(key, True)
                log_event(key, None, "owner", None, "dugout_wait", f"device={dev['name']}")
                return self.send(200, {"ok": True, "auto_resume": True})
            if path == "/api/accounts/login":
                if not body.get("confirmed"):
                    raise ValueError("second confirmation missing")
                v = start_login(str(body.get("name", "")), body.get("label"), (body.get("email") or None),
                                bool(body.get("open_browser")))
                log_event(None, None, "owner", None, "dugout_login_start", f"device={dev['name']} {v['account']}")
                return self.send(202, v)
            if path.startswith("/api/accounts/login/") and path.endswith("/code"):
                return self.send(200, submit_code(path.split("/")[4], str(body.get("code", ""))))
            if path == "/api/task/add":
                if not body.get("confirmed"):
                    raise ValueError("second confirmation missing")
                title = str(body.get("title", "")).strip()
                if not (3 <= len(title) <= 200):
                    raise ValueError("title must be 3-200 characters")
                tid, rk = vccpm.add_task(str(body.get("team")), title, str(body.get("priority") or "P1"),
                                         body.get("repo") or None, str(body.get("subrepo") or ""), str(body.get("note") or "")[:400],
                                         for_task=(str(body.get("for_task")).strip() or None) if body.get("for_task") else None)
                log_event(body.get("team"), tid, "owner", None, "dugout_add", f"device={dev['name']}")
                return self.send(200, {"id": tid, "repo": rk})
            if path.startswith("/api/team/") and path.endswith("/go"):
                key = path.split("/")[3]
                if not body.get("confirmed"):
                    raise ValueError("second confirmation missing")
                with connect() as con:
                    tids = [r["id"] for r in con.execute("select id from tasks where status='planned' and project=?", (key,))]
                if not tids:
                    raise ValueError("no planned tasks for this team")
                log_event(key, None, "owner", None, "dugout_go_all", f"device={dev['name']} {tids}")
                return self.send(202, spawn(f"go {key} ×{len(tids)}", ["go", *tids]))
            if path.startswith("/api/team/") and path.endswith("/plan"):
                key = path.split("/")[3]
                ids = [str(x) for x in (body.get("tasks") or [])][:5]
                if key not in vccpm.board()["projects"]:
                    raise ValueError("unknown team")
                args = ["play", key, "--tasks", str(max(1, len(ids)) if ids else 2)]
                for i in ids:
                    args += ["--task", i]
                if body.get("goal"):
                    args += ["--goal", str(body["goal"])[:300]]
                log_event(key, None, "owner", None, "dugout_plan", f"device={dev['name']} {ids}")
                return self.send(202, spawn(f"plan {key}", args))
            if path.startswith("/api/task/") and path.endswith("/action"):
                tid = path.split("/")[3]
                r = act(tid, body, dev)
                return self.send(202, job_view(r) if isinstance(r, dict) and r.get("proc") else
                                 {k: v for k, v in r.items() if k != "proc"})
            if path == "/api/unpair":
                with connect() as con:
                    con.execute("delete from push_subs where device_id=?", (dev["id"],))
                    con.execute("delete from devices where id=?", (dev["id"],))
                return self.send(200, {"ok": True})
        except (ValueError, SystemExit) as e:
            return self.send(400, {"error": str(e)})
        self.send(404, {"error": "not found"})


def serve(port=8787):
    vccpm.secure_state()                     # logs, scorebook and keys owner-only (the server also creates files)
    threading.Thread(target=resume_scheduler, daemon=True).start()
    threading.Thread(target=usage_refresher, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"🏏 Dugout listening on http://127.0.0.1:{port} (localhost only)", flush=True)
    srv.serve_forever()
