# VCCPM

Cricket-style orchestration for coding agents: several teams of headless agent sessions, each team with its own
LLM account, working your repos' TODO.md backlogs behind owner approval gates. Sessions run on **Claude Code**,
**OpenAI Codex** (OpenAI models, or local open models through Ollama / LM Studio) or **Gemini CLI**, chosen per
account, and the same umpire, checks and reviews apply to all of them.

| Role | Agent |
|---|---|
| Match Referee | supervisor across all teams (`vccpm scorecard --narrate`) |
| On-field Umpire | hook on every session (any engine) — blocks commits/deploys/secrets, logs every ball, holds play near usage limits |
| Third Umpire | DRS on disputed security findings (`vccpm drs`) |
| Captain | per-team owner: TODO.md → tasks → fielder briefs (`vccpm play`, `vccpm scout`) |
| Analyst | per-team documentation: product, architecture, devops, security, status (`vccpm analyse`) |
| Fielders | cover (features) · slip (bugs) · wicketkeeper (QA) · deep (infra) · gully (docs) |
| Short Leg | security review gate on every diff — critical = PR blocked + phone alert |
| Third Man | automatic checks (no LLM): runs each changed package's test / typecheck / lint on the baseline and on the change — only NEW failures count, one automatic fix round (`checks.py`) |
| Square Leg | code-quality review of every diff: correctness, tests, each acceptance criterion, scope — blocking issues send the task back |
| Coach | learning loop: turns findings, umpire denials, rejections, feedback and retries into lessons every role reads (`vccpm coach`, `vccpm lessons`) |

## Engines (which LLM a team uses)

Each account in `board.toml` names an `engine`; a team uses its account's engine. Mix them freely, e.g. Claude for
one team, Codex for another, and a local model for docs work.

| engine | CLI to install | Models | Sign-in |
|---|---|---|---|
| `claude` (default) | [Claude Code](https://code.claude.com) | Claude | `vccpm login <account>` (subscription), or an API key |
| `codex` | [OpenAI Codex CLI](https://developers.openai.com/codex) (`npm i -g @openai/codex`) | OpenAI; other providers through Codex `model_provider` config | `vccpm login <account>` (ChatGPT) or `api_key_env = "OPENAI_API_KEY"` |
| `codex` + `provider = "ollama"` / `"lmstudio"` | Codex CLI + [Ollama](https://ollama.com) or LM Studio | local open models (gpt-oss, Qwen, Llama, …) | none, runs on your machine |
| `gemini` | [Gemini CLI](https://geminicli.com) (`npm i -g @google/gemini-cli`) | Google Gemini | Google sign-in once (`vccpm login <account>` prints how) or `api_key_env = "GEMINI_API_KEY"` |

```toml
[accounts.openai]
engine      = "codex"
config_dir  = "~/.vccpm-accounts/openai"   # the engine's own profile (CODEX_HOME), never ~/.codex
api_key_env = "OPENAI_API_KEY"              # optional; the key is read from your environment, never stored
model       = "gpt-5.6-sol"                 # optional; per role: models = { fielder = "…", shortleg = "…" }

[accounts.local]
engine   = "codex"
provider = "ollama"
model    = "gpt-oss:20b"

[accounts.google]
engine     = "gemini"
config_dir = "~/.vccpm-accounts/google"    # GEMINI_CLI_HOME
```

How the laws are enforced per engine: every engine above supports a **blocking pre-tool hook**, and VCCPM installs
its umpire there for each session: Claude `PreToolUse` (session settings), Codex `PreToolUse` (inline `-c` config),
Gemini `BeforeTool` (a per-session system settings file, which outranks user and repo settings). Codex also runs
in its `workspace-write` / `read-only` sandbox. Engines without a blocking hook (e.g. Aider, OpenCode) are not
supported, because VCCPM won't run an agent it can't referee.

Differences to know:
- Subscription usage windows (the 80/90% alerts and the hold at `stop_at`) and pinned sign-in identity are read
  from Claude Code only. Codex and Gemini sessions still record tokens per session.
- The Dugout's remote sign-in popup is for Claude accounts; sign other engines in on the machine.
- Role prompts are prepended to the task prompt for Codex and Gemini (Claude gets them as an appended system prompt).

## Installation

Requirements on every system: Python 3.11+, git, rsync, Node.js (for the agent CLIs), and at least one engine CLI
from the table above. Optional: `gh` (pull requests), semgrep / gitleaks / osv-scanner (Short Leg's scanners),
Tailscale (Dugout from your phone).

```bash
git clone https://github.com/venky-eaas-alpha/vccpm-orchestrator.git vccpm && cd vccpm
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp examples/board.example.toml board.toml        # globals + your accounts (git-ignored)
mkdir -p teams && cp examples/team.example.toml teams/<key>.toml   # one file per team (git-ignored)
export PATH="$PWD/bin:$PATH"                     # add to your shell profile
vccpm init && vccpm login <account>              # each account gets its own profile dir
vccpm doctor
```

### macOS
- `brew install python git rsync node` (Xcode's git works too), then the engine CLI(s).
- Notifications: `notify = "macos"` in `board.toml` (Notification Center).
- Dugout as a login service: `vccpm serve --install` (launchd agent `ai.vccpm.dugout`).
- Optional A2A intake service:
  `sed -e "s#__VCCPM_HOME__#$PWD#g" -e "s#__HOME__#$HOME#g" launchd/ai.vccpm.a2a.plist.template > ~/Library/LaunchAgents/ai.vccpm.a2a.plist`
  then `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/ai.vccpm.a2a.plist`.

### Linux (Ubuntu/Debian, Fedora, Arch, …)
- Debian/Ubuntu: `sudo apt install python3 python3-venv git rsync nodejs npm` (Fedora: `dnf install python3 git rsync nodejs`).
  Use Node 20+ (nodesource or `nvm` if your distro's is older), then the engine CLI(s).
- Notifications: `notify = "linux"` (uses `notify-send`, from `libnotify-bin` / `libnotify`), or `"none"`.
- Dugout as a service: `vccpm serve --install` writes and enables a systemd user unit (`vccpm-dugout.service`);
  run `loginctl enable-linger $USER` so it keeps running after you log out.
- A2A intake service: run `.venv/bin/python a2a.py serve` under a similar systemd user unit.
- Headless servers: sign Claude in with `claude setup-token` or an API key, Codex with `api_key_env`, Gemini with
  `api_key_env`; the browser sign-in flows need a desktop.

### Windows
- Use **WSL 2** (Ubuntu): `wsl --install -d Ubuntu`, then follow the Linux steps inside WSL. VCCPM relies on POSIX
  tools (git worktrees, rsync, `nice`, file locks), so native Windows Python is not supported.
- Keep your repos inside the WSL filesystem (e.g. `~/code/...`) rather than `/mnt/c/...`: much faster, and file
  watching / symlinked `node_modules` behave.
- Notifications: `notify = "none"` (or `"linux"` with a WSLg desktop). For the Dugout, run `vccpm serve` in WSL
  (systemd works in WSL 2 when `systemd=true` is set in `/etc/wsl.conf`) and install Tailscale on Windows or in WSL.

Everything that is yours stays out of git: `board.toml`, `teams/`, `.secrets/`, `library/` (team docs and lessons),
`scorebook.db`, `worktrees/`, `jobs/`, logs. `.gitignore` is a whitelist, so new runtime files are ignored by default.

## Quick start
```bash
vccpm doctor && vccpm usage --refresh   # setup + subscription usage (Claude accounts)
vccpm play all --plan-only              # every captain's team sheet
vccpm play all                          # all teams bat in parallel (own accounts)
vccpm scorecard                         # the score
vccpm approve <task>                    # you decide: apply / commit / push+PR (asks each)
vccpm analyse all                       # refresh the team libraries in library/<team>/
vccpm lessons list <team>               # what the Coach has learned (library/<team>/lessons.md)
vccpm feedback <task> "…"               # teach the Coach (good or bad); --lesson to apply it now
vccpm lessons add <team|*> "…" --role fielder   # your own rule, ranked first
vccpm serve --install && vccpm pair     # Dugout phone app (via Tailscale)
```
Config: `board.toml` (globals, accounts, usage, dugout) and `teams/<key>.toml` (one per team).

## Quality pipeline (every fielder change)
1. Fielder works in a crease with your `node_modules` / `.venv` linked in (installs are blocked), self-checks
   (diff, package checks, each acceptance criterion) and reports per-criterion evidence.
2. Third Man runs the changed packages' checks on baseline vs change. New failures → straight back to the fielder
   once (`[vccpm] check_retries`). Configure per repo with `checks` / `checks_auto` (see `checks.py`).
3. Square Leg (quality) and Short Leg (security) review in parallel.
4. Umpire: critical security → blocked; high security, blocking review issue or new check failure → Fix needed;
   otherwise Ready for your approval. At most `max_fielders_total` fielders run at once on the machine.

## Learning loop (Coach)
- Signals: Short Leg findings, umpire denials, rejections + `vccpm feedback` notes, retries/maidens/timeouts,
  DRS verdicts, and `lessons` fielders report in their result JSON.
- Before each `play` (when there are ≥ `[coach] min_signals` new signals) the Coach clusters them into
  lessons: new / reinforce / sharpen / retire. Owner lessons rank first and only you can retire them.
- Lessons go into captain briefs (as acceptance criteria), fielder and proposal prompts, and Short Leg reviews,
  filtered by role and repo. A mistake repeated after its lesson was in the prompts counts as a *repeat*;
  at 3 you get a phone alert suggesting a hard guardrail (umpire rule, test, lint).
- Things only you can change (umpire false positives, TODOs worth adding) come back as Coach suggestions.

## A2A endpoint (other agents → VCCPM)
- `a2a.py` serves the Agent2Agent protocol (v0.3 JSON-RPC) on `http://127.0.0.1:8790` (LaunchAgent `ai.vccpm.a2a`,
  log `a2a.log`). Agent card: `/.well-known/agent-card.json`. Bearer token in `.secrets/a2a_token` (0600).
- Skills: `team-stack-profiles` (each team's stack from its repos, via `stack.py`, cached in `library/<team>/stack.json`)
  and `security-finding-intake` (files a P0/P1 task in the team's TODO.md **on hold** → A2A state `input-required`).
- Nothing is worked on until you `vccpm release <task>` (or Release in Dugout); the captain plan → `go` gate still applies.
  Repos with `todo_writable = false` / `backlog = "linked"` are never written — the task goes to the team's primary repo.
- Example client: a news/vulnerability radar agent hands over findings that match a team's stack.

## License

VCCPM is **source-available for noncommercial use** under the [PolyForm Noncommercial License 1.0.0](LICENSE)
(see also [NOTICE](NOTICE)). Personal use, research, education, hobby projects and use by charitable, educational,
public-research and government organisations are permitted. Any commercial use, including using VCCPM inside a
business or selling services built on it, needs a separate licence from the copyright holder: open an issue to ask.
Because it restricts commercial use, this is not an OSI "open source" licence.
