"""VCCPM A2A endpoint — lets other agents talk to VCCPM over the Agent2Agent protocol.

Transport: A2A v0.3 JSON-RPC 2.0 over HTTP, bound to 127.0.0.1 only.
Agent Card: GET /.well-known/agent-card.json
Auth:       Authorization: Bearer <token in .secrets/a2a_token> (generated on first start, 0600)

Skills (route with a DataPart {"skill": "<id>", ...} or message.metadata.skill):
  team-stack-profiles      → completed Task with a DataPart artifact: every team's stack
                             (repos, clouds, platforms, components + versions, Analyst summary).
  security-finding-intake  → files a backlog task for ONE team, ON HOLD, and returns a Task in
                             state input-required. Nothing is worked on until the owner releases it
                             (`vccpm release <id>` or Release in Dugout); after that the normal
                             captain plan → `go` approval still applies.

Methods: message/send, tasks/get (state follows the live VCCPM task), tasks/cancel (only while
still awaiting the owner; it stays in TODO.md for the owner to delete).

Guarantees the owner asked for: VCCPM only accepts findings for a known team; linked-only
repos (todo_writable=false / backlog=linked) are never written to — the task goes to the team's
primary repo with the affected repo named; duplicates (same team + vulnerability) return the
existing task; every intake is logged as a scorebook event and announced on the Mac + Dugout.

Run:  .venv/bin/python a2a.py serve        (LaunchAgent ai.vccpm.a2a)
      .venv/bin/python a2a.py card | token
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path(__file__).resolve().parent
sys.path.insert(0, str(HOME))

import stack  # noqa: E402
import vccpm  # noqa: E402
from scorebook import connect, log_event, now  # noqa: E402

PORT = int(os.environ.get("VCCPM_A2A_PORT", "8790"))
TOKEN_FILE = HOME / ".secrets" / "a2a_token"
LOCK = threading.Lock()
SOURCE_TAG = "via A2A"


def token() -> str:
    TOKEN_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(32))
        os.chmod(TOKEN_FILE, 0o600)
    return TOKEN_FILE.read_text().strip()


def schema():
    with connect() as con:
        con.execute("""create table if not exists a2a_tasks(
            id text primary key, context_id text, skill text, peer text, team text, vccpm_task text,
            dedupe text unique, state text, request text, created text, updated text)""")


def card() -> dict:
    return {
        "protocolVersion": "0.3.0",
        "name": "VCCPM",
        "description": ("Cricket-style orchestration of Claude Code teams. "
                        "Shares each team's technology stack and accepts security findings into a team's "
                        "backlog — held until the owner confirms."),
        "url": f"http://127.0.0.1:{PORT}/",
        "preferredTransport": "JSONRPC",
        "version": "1.0.0",
        "provider": {"organization": "VCCPM (local)", "url": f"http://127.0.0.1:{PORT}/"},
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer",
                                       "description": "Token from <vccpm>/.secrets/a2a_token"}},
        "security": [{"bearer": []}],
        "defaultInputModes": ["application/json", "text/plain"],
        "defaultOutputModes": ["application/json", "text/plain"],
        "skills": [
            {"id": "team-stack-profiles", "name": "Team stack profiles",
             "description": "Each team's repos, clouds, platforms and dependency/infra components with versions.",
             "tags": ["stack", "sbom", "inventory"], "inputModes": ["application/json"], "outputModes": ["application/json"],
             "examples": ['{"skill":"team-stack-profiles","refresh":false}']},
            {"id": "security-finding-intake", "name": "Security finding intake",
             "description": ("File a vulnerability that affects a specific team as a backlog task ON HOLD. "
                             "Returns state input-required until the owner releases it."),
             "tags": ["security", "vulnerability", "backlog", "human-in-the-loop"],
             "inputModes": ["application/json"], "outputModes": ["application/json"],
             "examples": ['{"skill":"security-finding-intake","team":"web","finding":{"id":"CVE-…","severity":"CRITICAL",'
                          '"component":"ingress-nginx","repo":"web-platform","evidence":"…","fixed":"1.13.4"}}']},
        ],
    }


# ─────────────────────────── A2A objects ───────────────────────────

def _text_msg(text, context_id, task_id):
    return {"kind": "message", "role": "agent", "messageId": str(uuid.uuid4()), "contextId": context_id,
            "taskId": task_id, "parts": [{"kind": "text", "text": text}]}


def _task(tid, context_id, state, text, data=None):
    t = {"kind": "task", "id": tid, "contextId": context_id,
         "status": {"state": state, "timestamp": now(), "message": _text_msg(text, context_id, tid)},
         "artifacts": []}
    if data is not None:
        t["artifacts"].append({"artifactId": f"{tid}-result", "name": "result", "parts": [{"kind": "data", "data": data}]})
    return t


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


@contextlib.contextmanager
def quiet():
    """vccpm helpers print and sys.exit on bad input — keep both out of the server."""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            yield buf
    except SystemExit as e:
        raise RpcError(-32602, f"VCCPM refused: {e}")


# ─────────────────────────── live state mapping ───────────────────────────

def vccpm_state(vtid):
    """Map the VCCPM task to an A2A TaskState."""
    with connect() as con:
        r = con.execute("select status, owner, report from tasks where id=?", (vtid,)).fetchone()
    if not r:
        return "canceled", "The task is no longer in VCCPM (removed from TODO.md)."
    st, owner, report = r["status"], r["owner"] or "", r["report"] or ""
    if owner == vccpm.HOLD_OWNER:
        return "input-required", f"{vtid} is on hold — awaiting owner: `vccpm release {vtid}` or Release in Dugout."
    if st in ("done", "committed"):
        return "completed", f"{vtid} is done ({st})."
    if '"rejected"' in report and st == "pending":
        return "rejected", f"{vtid} was rejected by the owner."
    return "working", f"{vtid} accepted by the owner — status '{st}'."


# ─────────────────────────── skills ───────────────────────────

def skill_stacks(data, context_id):
    b = vccpm.board()
    teams = {}
    with quiet():
        for key in b["projects"]:
            teams[key] = stack.profile(b, vccpm.project(b, key), refresh=bool(data.get("refresh")))
    tid = str(uuid.uuid4())
    return _task(tid, context_id, "completed", f"Stack profiles for {len(teams)} team(s).", {"teams": teams})


def _priority(f):
    sev = (f.get("severity") or "").upper()
    return "P0" if f.get("kev") or sev == "CRITICAL" or (f.get("cvss") or 0) >= 9 else "P1"


def skill_intake(data, context_id, peer):
    f = data.get("finding") or {}
    team = data.get("team")
    vid = (f.get("id") or "").strip()
    if not team or not vid:
        raise RpcError(-32602, "team and finding.id are required")
    b = vccpm.board()
    if team not in b["projects"]:
        raise RpcError(-32602, f"unknown team '{team}'", {"teams": list(b["projects"])})
    dedupe = f"{team}|{vid}"
    with LOCK:
        schema()
        with connect() as con:
            row = con.execute("select * from a2a_tasks where dedupe=?", (dedupe,)).fetchone()
        if row:
            state, text = vccpm_state(row["vccpm_task"])
            return _task(row["id"], row["context_id"], state, f"Already filed: {text}",
                         {"vccpm_task": row["vccpm_task"], "team": team, "duplicate": True})

        with quiet():
            p = vccpm.project(b, team)
            target = next((r for r in p["repos"] if r["key"] == f.get("repo")), None)
            affected_repo = f.get("repo") or ""
            if target is None or not target["todo_writable"] or target["backlog"] == "linked":
                target = next((r for r in p["repos"] if r.get("primary")), p["repos"][0])
            prio = _priority(f)
            comp = (f.get("component") or "").strip()[:60]
            score = f" (CVSS {f['cvss']})" if f.get("cvss") is not None else ""
            n = int(f.get("count") or 1)
            more = f" (+{n - 1} more)" if n > 1 else ""
            title = f"Security: {vid}{more}{' in ' + comp if comp else ''}{score}"
            note_bits = [f.get("summary") or f.get("title") or ""]
            if affected_repo and affected_repo != target["key"]:
                note_bits.append(f"affects repo {affected_repo}")
            if f.get("evidence"):
                note_bits.append(f"evidence: {f['evidence']}")
            if f.get("aliases"):
                note_bits.append("also " + ", ".join(f["aliases"][:12]) + (" …" if len(f["aliases"]) > 12 else ""))
            if f.get("fixed"):
                note_bits.append(f"fix: {f['fixed']}")
            if f.get("kev"):
                note_bits.append("ACTIVELY EXPLOITED (CISA KEV)")
            if f.get("url"):
                note_bits.append(f["url"])
            note_bits.append(f"{SOURCE_TAG} from {peer} — on hold until you confirm")
            note = " · ".join(x for x in note_bits if x)[:900].replace("\n", " ")
            subrepo = f.get("subrepo") or ""
            vtid, rk = vccpm.add_task(team, title, prio, target["key"], subrepo if target["mode"] == "umbrella" else "", note)
            vccpm.hold_task(vtid, f"Awaiting owner confirmation — {vid} reported by {peer}")
        tid = str(uuid.uuid4())
        with connect() as con:
            con.execute("insert into a2a_tasks values(?,?,?,?,?,?,?,?,?,?,?)",
                        (tid, context_id, "security-finding-intake", peer, team, vtid, dedupe, "input-required",
                         json.dumps(data)[:20000], now(), now()))
    log_event(team, vtid, "a2a", None, "a2a_intake", f"{peer}: {vid} → {rk} {prio} (on hold)")
    vccpm.notify(f"Security finding from {peer}", f"{p['name']} {vtid}: {vid}{' in ' + comp if comp else ''} — on hold, "
                 f"`vccpm release {vtid}` to let captains plan it", team, vtid, mobile=True, kind="security",
                 body=f"{team} {vtid} · security finding awaiting you")
    return _task(tid, context_id, "input-required",
                 f"Filed {vtid} in {p['name']}/{rk}/TODO.md as {prio}, ON HOLD. Awaiting owner: "
                 f"`vccpm release {vtid}` or Release in Dugout.",
                 {"vccpm_task": vtid, "team": team, "repo": rk, "priority": prio, "duplicate": False})


# ─────────────────────────── JSON-RPC ───────────────────────────

def m_send(params, peer):
    msg = params.get("message") or {}
    if msg.get("role") != "user" or not isinstance(msg.get("parts"), list):
        raise RpcError(-32602, "params.message with role 'user' and parts[] required")
    data = next((pt.get("data") for pt in msg["parts"] if pt.get("kind") == "data" and isinstance(pt.get("data"), dict)), {})
    skill = data.get("skill") or (msg.get("metadata") or {}).get("skill")
    ctx = msg.get("contextId") or str(uuid.uuid4())
    if skill == "team-stack-profiles":
        return skill_stacks(data, ctx)
    if skill == "security-finding-intake":
        return skill_intake(data, ctx, peer)
    raise RpcError(-32004, f"unsupported skill '{skill}'", {"skills": [s["id"] for s in card()["skills"]]})


def m_get(params, peer):
    schema()
    with connect() as con:
        row = con.execute("select * from a2a_tasks where id=?", (params.get("id"),)).fetchone()
    if not row:
        raise RpcError(-32001, "Task not found")
    state, text = vccpm_state(row["vccpm_task"])
    if state != row["state"]:
        with connect() as con:
            con.execute("update a2a_tasks set state=?, updated=? where id=?", (state, now(), row["id"]))
    return _task(row["id"], row["context_id"], state, text, {"vccpm_task": row["vccpm_task"], "team": row["team"]})


def m_cancel(params, peer):
    t = m_get(params, peer)
    if t["status"]["state"] != "input-required":
        raise RpcError(-32002, "Task cannot be canceled — the owner has already acted on it")
    vt = t["artifacts"][0]["parts"][0]["data"]["vccpm_task"]
    with connect() as con:
        con.execute("update a2a_tasks set state='canceled', updated=? where id=?", (now(), t["id"]))
    log_event(t["artifacts"][0]["parts"][0]["data"]["team"], vt, "a2a", None, "a2a_cancel", peer)
    return _task(t["id"], t["contextId"], "canceled", f"Canceled by {peer}; {vt} stays on hold in TODO.md for the owner.")


METHODS = {"message/send": m_send, "tasks/get": m_get, "tasks/cancel": m_cancel}


class Handler(BaseHTTPRequestHandler):
    server_version = "VCCPM-A2A"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/.well-known/agent-card.json", "/.well-known/agent.json"):
            return self._send(200, card())
        if self.path == "/health":
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not secrets.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token()}"):
            return self._send(401, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "unauthorized"}})
        try:
            req = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 2_000_000)) or b"{}")
        except json.JSONDecodeError:
            return self._send(200, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
        rid = req.get("id")
        fn = METHODS.get(req.get("method"))
        if req.get("jsonrpc") != "2.0" or fn is None:
            return self._send(200, {"jsonrpc": "2.0", "id": rid,
                                    "error": {"code": -32601 if fn is None else -32600, "message": "method not found"}})
        peer = (self.headers.get("X-A2A-Agent") or "unknown agent")[:60]
        try:
            return self._send(200, {"jsonrpc": "2.0", "id": rid, "result": fn(req.get("params") or {}, peer)})
        except RpcError as e:
            err = {"code": e.code, "message": e.message}
            if e.data is not None:
                err["data"] = e.data
            return self._send(200, {"jsonrpc": "2.0", "id": rid, "error": err})
        except Exception as e:  # noqa: BLE001
            log_event(None, None, "a2a", None, "a2a_error", f"{type(e).__name__}: {e}"[:300])
            return self._send(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "internal error"}})


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "card":
        print(json.dumps(card(), indent=1))
    elif cmd == "token":
        token()
        print(TOKEN_FILE)
    elif cmd == "serve":
        token()
        schema()
        print(f"VCCPM A2A listening on http://127.0.0.1:{PORT}/", flush=True)
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    else:
        sys.exit("usage: a2a.py serve|card|token")


if __name__ == "__main__":
    main()
