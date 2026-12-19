"""Engines — the agent CLIs VCCPM can drive. One account = one engine.

Every engine must support a blocking pre-tool hook, because the umpire (hooks/umpire.py) is how VCCPM enforces
its laws (no commits/pushes/deploys, no secrets, writes only inside the crease, capped test workers, …).

    engine  CLI                        models                                        hook used by the umpire
    claude  Claude Code (`claude -p`)  Claude: subscription sign-in, or an Anthropic  PreToolUse (settings JSON)
                                        API key (api_key_env → ANTHROPIC_API_KEY)
    codex   OpenAI Codex (`codex exec`) OpenAI (ChatGPT sign-in or API key); local    PreToolUse (inline -c config)
                                        open models via Ollama / LM Studio (--oss);
                                        other providers via Codex model_provider config
    gemini  Gemini CLI (`gemini -p`)   Google Gemini (Google sign-in, API key, Vertex) BeforeTool (session settings file)

Account config (board.toml):

    [accounts.openai]
    engine      = "codex"
    config_dir  = "~/.vccpm-accounts/openai"    # CODEX_HOME — its own profile, never ~/.codex
    api_key_env = "OPENAI_API_KEY"               # optional: else `vccpm login openai` (ChatGPT sign-in)
    model       = "gpt-5.6-sol"                  # optional default; per role: models = { fielder = "…" }

    [accounts.local]
    engine      = "codex"
    provider    = "ollama"                       # or "lmstudio": local open models, no cloud account
    model       = "gpt-oss:20b"

    [accounts.google]
    engine      = "gemini"
    config_dir  = "~/.vccpm-accounts/google"    # GEMINI_CLI_HOME
    api_key_env = "GEMINI_API_KEY"
"""
from __future__ import annotations

import json
import os
import shlex
import tempfile
from pathlib import Path

DEFAULT_HOME = {"claude": "~/.claude", "codex": "~/.codex", "gemini": "~"}
# Claude Code: load no user / project / local settings files, no MCP servers, no skills (see _claude)
ISOLATION_FLAGS = ["--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}',
                   "--disable-slash-commands"]
BINARY = {"claude": "claude", "codex": "codex", "gemini": "gemini"}
KEY_ENV = {"claude": "ANTHROPIC_API_KEY", "codex": "CODEX_API_KEY", "gemini": "GEMINI_API_KEY"}  # where api_key_env goes


def engine_of(acc: dict) -> str:
    e = (acc.get("engine") or "claude").lower()
    if e not in BINARY:
        raise SystemExit(f"unknown engine '{e}' (supported: {', '.join(BINARY)})")
    return e


def model_for(b: dict, acc: dict, role: str, model_role: str | None) -> str:
    """Account-level models win; board [models] only applies to Claude accounts (they are Claude model names)."""
    key = model_role or role
    m = (acc.get("models") or {}).get(key) or acc.get("model") or ""
    if not m and engine_of(acc) == "claude":
        m = (b.get("models") or {}).get(key, "")
    return m


def umpire_cmd(python: str, umpire: Path, env: dict, event: str) -> str:
    """The hook command with the session's VCCPM_* values baked in (Gemini runs hooks in a sanitized env)."""
    pairs = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in sorted(env.items()) if k.startswith("VCCPM_"))
    return f"env {pairs} {shlex.quote(python)} {shlex.quote(str(umpire))} {event}"


# ── repo config the engine would load on its own (isolation not verified for codex / gemini) ──────────────
def repo_config_risk(engine: str, dirs) -> list[str]:
    """Files in the session's directories (and their parents up to the git root) through which a repo could add its
    own hooks or MCP servers to a Codex / Gemini session. Claude is isolated by flags, so it returns nothing there."""
    if engine not in ("codex", "gemini"):
        return []
    found = []
    for d in dirs:
        p = Path(d).resolve()
        for cur in [p, *p.parents]:
            if engine == "codex":
                for f in (cur / ".codex" / "hooks.json", cur / ".codex" / "config.toml"):
                    if f.is_file():
                        found.append(str(f))
            else:
                f = cur / ".gemini" / "settings.json"
                if f.is_file():
                    try:
                        cfg = json.loads(f.read_text() or "{}")
                    except ValueError:
                        cfg = {"unreadable": True}
                    if any(k in cfg for k in ("hooks", "mcpServers", "unreadable")):
                        found.append(str(f))
            if (cur / ".git").exists():          # the project root: Codex / Gemini stop looking here too
                break
    return sorted(set(found))


# ── command builders ───────────────────────────────────────────────────────────────────────────
def build(engine: str, *, prompt: str, system_file: Path, cwd, acc: dict, model: str, allowed, denied,
          add_dirs, readonly: bool, python: str, umpire: Path, vccpm_env: dict, isolate: bool = True,
          kit=None) -> tuple[list, dict, list]:
    """(argv, extra env, temp files to delete afterwards). kit = the role's skill plugin dir (Claude only)."""
    if engine == "claude":
        return _claude(prompt, system_file, model, allowed, denied, add_dirs, readonly, python, umpire, isolate, kit)
    role_text = Path(system_file).read_text()
    full = f"{role_text}\n\n---\n\n{prompt}"                # no system-prompt flag on these CLIs: prepend the role
    if engine == "codex":
        return _codex(full, cwd, acc, model, add_dirs, readonly, python, umpire, vccpm_env)
    return _gemini(full, acc, model, add_dirs, readonly, python, umpire, vccpm_env)


def _claude(prompt, system_file, model, allowed, denied, add_dirs, readonly, python, umpire, isolate=True, kit=None):
    hook = f'"{python}" "{umpire}"'
    hooks = {ev: [{"matcher": "*", "hooks": [{"type": "command", "command": f"{hook} {ev}", "timeout": 30}]}]
             for ev in ("PreToolUse", "PostToolUse")}
    hooks.update({ev: [{"hooks": [{"type": "command", "command": f"{hook} {ev}", "timeout": 30}]}]
                  for ev in ("Stop", "SubagentStop")})
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--append-system-prompt-file", str(system_file),
           "--settings", json.dumps({"hooks": hooks}),
           "--permission-mode", "default" if readonly else "acceptEdits"]
    if isolate:
        # Same guardrails on every session: load NO user / project / local settings files (so a repo's or a
        # profile's own hooks, permission rules and plugins never run inside a VCCPM session; only VCCPM's
        # --settings above apply), no MCP servers (not the repo's, not the account's claude.ai connectors),
        # no skills or slash commands. Verified on Claude Code 2.1: planted project Stop / prompt hooks stop
        # firing, VCCPM's PreToolUse umpire still blocks. The repo's CLAUDE.md still loads (no flag short of
        # --bare, which ignores subscription sign-ins).
        if kit:   # skills allowed, but only the role kit's (account skills never load; the umpire refuses others)
            cmd += [f for f in ISOLATION_FLAGS if f != "--disable-slash-commands"] + ["--plugin-dir", str(kit)]
        else:
            cmd += ISOLATION_FLAGS
    if allowed:
        cmd += ["--allowedTools", *allowed]
    if denied:
        cmd += ["--disallowedTools", *denied]
    for d in add_dirs:
        cmd += ["--add-dir", str(d)]
    if model:
        cmd += ["--model", model]
    return cmd, {}, []


def _toml_str(s: str) -> str:
    return json.dumps(s)          # a JSON string literal is a valid TOML basic string


def _codex(prompt, cwd, acc, model, add_dirs, readonly, python, umpire, vccpm_env):
    def hook(event, matcher=True):
        group = f'{{hooks=[{{type="command", command={_toml_str(umpire_cmd(python, umpire, vccpm_env, event))}, timeout=30}}]'
        return group + (', matcher=".*"}' if matcher else "}")
    cmd = ["codex", "exec", "--json", "--skip-git-repo-check", "--ephemeral",
           "--sandbox", "read-only" if readonly else "workspace-write",
           "--cd", str(cwd), "--dangerously-bypass-hook-trust",       # the hook is VCCPM's own umpire
           "-c", f"hooks.PreToolUse=[{hook('PreToolUse')}]",
           "-c", f"hooks.PostToolUse=[{hook('PostToolUse')}]",
           "-c", f"hooks.Stop=[{hook('Stop', matcher=False)}]"]
    if not readonly:      # fielders may install packages into their own crease (the umpire keeps it there)
        cmd += ["-c", "sandbox_workspace_write.network_access=true"]
    if acc.get("provider") in ("ollama", "lmstudio"):
        cmd += ["--oss", "--local-provider", acc["provider"]]
    for d in add_dirs:
        cmd += ["--add-dir", str(d)]
    if model:
        cmd += ["--model", model]
    cmd.append(prompt)
    return cmd, {}, []


def _gemini(prompt, acc, model, add_dirs, readonly, python, umpire, vccpm_env):
    settings = {
        "hooksConfig": {"enabled": True},
        "hooks": {
            "BeforeTool": [{"matcher": ".*", "hooks": [{"type": "command", "name": "vccpm-umpire", "timeout": 30000,
                                                         "command": umpire_cmd(python, umpire, vccpm_env, "BeforeTool")}]}],
            "AfterTool": [{"matcher": ".*", "hooks": [{"type": "command", "name": "vccpm-scorer", "timeout": 30000,
                                                        "command": umpire_cmd(python, umpire, vccpm_env, "AfterTool")}]}],
            "AfterAgent": [{"hooks": [{"type": "command", "name": "vccpm-stop", "timeout": 30000,
                                       "command": umpire_cmd(python, umpire, vccpm_env, "AfterAgent")}]}],
        },
    }
    if readonly:
        settings["tools"] = {"exclude": ["write_file", "replace"]}
    fd, path = tempfile.mkstemp(prefix="vccpm-gemini-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(settings, f)
    # system settings take precedence over the user's and the project's, so a repo's .gemini/ can't switch the umpire off
    env = {"GEMINI_CLI_SYSTEM_SETTINGS_PATH": path, "GEMINI_SANDBOX": "false"}
    cmd = ["gemini", "-p", prompt, "--output-format", "stream-json", "--approval-mode", "yolo"]
    for d in list(add_dirs)[:5]:
        cmd += ["--include-directories", str(d)]
    if model:
        cmd += ["--model", model]
    return cmd, env, [path]


# ── output parsers → {result, session_id, is_error, usage{input_tokens, output_tokens}, cost, turns, ms, rate} ───
def parse(engine: str, out: str) -> dict:
    lines = []
    for line in (out or "").splitlines():
        try:
            lines.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return {"claude": _p_claude, "codex": _p_codex, "gemini": _p_gemini}[engine](lines)


def _p_claude(ev):
    res, rate = None, None
    for d in ev:
        if d.get("type") == "result":
            res = d
        elif d.get("type") == "rate_limit_event":
            rate = d.get("rate_limit_info") or rate
    if res is None:
        return {"result": None, "rate": rate}
    u = res.get("usage") or {}
    return {"result": res.get("result", ""), "session_id": res.get("session_id"), "is_error": bool(res.get("is_error")),
            "usage": {"input_tokens": (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                      + (u.get("cache_creation_input_tokens") or 0), "output_tokens": u.get("output_tokens")},
            "cost": res.get("total_cost_usd"), "turns": res.get("num_turns"), "ms": res.get("duration_ms"), "rate": rate}


def _p_codex(ev):
    text, sid, err, tin, tout, turns = None, None, None, 0, 0, 0
    for d in ev:
        t = d.get("type", "")
        if t == "thread.started":
            sid = d.get("thread_id") or sid
        elif t == "item.completed" and (d.get("item") or {}).get("type") == "agent_message":
            text = d["item"].get("text", "")
        elif t == "turn.completed":
            turns += 1
            u = d.get("usage") or {}
            tin += u.get("input_tokens") or 0
            tout += (u.get("output_tokens") or 0) + (u.get("reasoning_output_tokens") or 0)
        elif t in ("turn.failed", "error"):
            err = json.dumps(d.get("error") or d)[:1500]
    if text is None and err is None:
        return {"result": None}
    return {"result": text if text is not None else err, "session_id": sid, "is_error": text is None,
            "usage": {"input_tokens": tin, "output_tokens": tout}, "cost": None, "turns": turns, "ms": None}


def _p_gemini(ev):
    parts, final, sid, err, tin, tout = [], None, None, None, 0, 0
    for d in ev:
        t = d.get("type", "")
        if t == "init":
            sid = d.get("session_id") or d.get("sessionId") or sid
        elif t == "message" and d.get("role") in ("assistant", "model"):
            c = d.get("content")
            parts.append(c if isinstance(c, str) else "".join(x.get("text", "") for x in (c or []) if isinstance(x, dict)))
        elif t == "result":
            final = d.get("response") if isinstance(d.get("response"), str) else final
            if d.get("status") == "error" or d.get("error"):
                err = json.dumps(d.get("error") or d)[:1500]
            for u in _usage_dicts(d.get("stats") or d):
                tin += u.get("input_tokens") or u.get("inputTokens") or u.get("prompt") or 0
                tout += u.get("output_tokens") or u.get("outputTokens") or u.get("candidates") or 0
        elif t == "error" and d.get("severity") in (None, "error", "fatal"):
            err = json.dumps(d)[:1500]
    text = final if final is not None else ("".join(parts) if parts else None)
    if text is None and err is None:
        return {"result": None}
    return {"result": text if text is not None else err, "session_id": sid, "is_error": text is None and err is not None,
            "usage": {"input_tokens": tin, "output_tokens": tout}, "cost": None, "turns": None, "ms": None}


def _usage_dicts(stats):
    """Token counters wherever Gemini puts them (overall or per model)."""
    out = []
    if not isinstance(stats, dict):
        return out
    if any(k in stats for k in ("input_tokens", "inputTokens", "output_tokens", "outputTokens")):
        out.append(stats)
    for v in stats.values():
        if isinstance(v, dict):
            out += _usage_dicts(v)
    return out


def cleanup(paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def login_hint(engine: str, acc_name: str, acc: dict, home: str) -> list[str]:
    """How to sign an account in (non-Claude engines)."""
    if engine == "codex":
        if acc.get("provider") in ("ollama", "lmstudio"):
            return [f"'{acc_name}' uses local models via {acc['provider']}: start it and pull the model "
                    f"(e.g. `ollama pull {acc.get('model') or 'gpt-oss:20b'}`). No sign-in needed."]
        if acc.get("api_key_env"):
            return [f"'{acc_name}' signs in with the API key in ${acc['api_key_env']} (passed to Codex as CODEX_API_KEY)."]
        return [f"CODEX_HOME={home} codex login"]
    if engine == "gemini":
        if acc.get("api_key_env"):
            return [f"'{acc_name}' uses the API key in ${acc['api_key_env']} (passed to Gemini CLI as GEMINI_API_KEY)."]
        return [f"GEMINI_CLI_HOME={home} gemini   # choose 'Login with Google' once, then /quit"]
    return []
