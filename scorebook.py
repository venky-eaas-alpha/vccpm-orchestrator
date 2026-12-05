"""Scorebook — the shared SQLite ledger every role writes to."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(__file__).resolve().parent
DB = HOME / "scorebook.db"

SCHEMA = """
create table if not exists tasks(
  id text primary key, project text, repo text, todo_path text, title text,
  priority text, position text, status text, todo_status text, owner text, subrepo text,
  branch text, workdir text, baseline text, brief text, proposal text,
  report text, attempts integer default 0, created text, updated text);
create table if not exists overs(
  id integer primary key, project text, task_id text, role text,
  session_id text, started text, ended text, duration_ms integer,
  turns integer, cost_usd real, input_tokens integer, output_tokens integer,
  outcome text, maiden integer default 0);
create table if not exists events(
  id integer primary key, ts text, project text, task_id text, role text,
  session_id text, kind text, detail text);
create table if not exists findings(
  id integer primary key, project text, task_id text, severity text,
  title text, file text, line integer, detail text,
  status text default 'open', verdict text, created text);
create table if not exists devices(
  id integer primary key, name text, token_hash text unique, created text, last_seen text);
create table if not exists pair_codes(
  code_hash text primary key, expires text, attempts integer default 0);
create table if not exists push_subs(
  id integer primary key, device_id integer, endpoint text unique, json text, created text);
create table if not exists lessons(
  id integer primary key, project text, repo text default '', roles text default 'fielder',
  text text, kind text default 'quality', source text default 'coach', evidence text default '',
  hits integer default 1, repeats integer default 0, served integer default 0,
  status text default 'active', retired_reason text, created text, updated text, last_seen text);
create index if not exists ev_task on events(task_id);
create index if not exists ev_proj on events(project, ts);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _Conn(sqlite3.Connection):
    """`with connect() as con:` commits AND closes (plain sqlite3 only commits, leaking a file handle)."""
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def connect():
    con = sqlite3.connect(DB, timeout=30, factory=_Conn)
    con.row_factory = sqlite3.Row
    con.execute("pragma journal_mode=wal")
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("pragma table_info(tasks)")}
    if "seed" not in cols:
        con.execute("alter table tasks add column seed text")
    ocols = {r[1] for r in con.execute("pragma table_info(overs)")}
    if "account" not in ocols:
        con.execute("alter table overs add column account text")
    if "linked_to" not in cols:
        con.execute("alter table tasks add column linked_to text")
    if "checks" not in cols:
        con.execute("alter table tasks add column checks text")
    if "files" not in cols:
        con.execute("alter table tasks add column files text")
    fcols = {r[1] for r in con.execute("pragma table_info(findings)")}
    if "kind" not in fcols:
        con.execute("alter table findings add column kind text default 'security'")
    return con


def log_event(project, task_id, role, session_id, kind, detail):
    with connect() as con:
        con.execute(
            "insert into events(ts,project,task_id,role,session_id,kind,detail)"
            " values(?,?,?,?,?,?,?)",
            (now(), project, task_id, role, session_id, kind, (detail or "")[:2000]),
        )
