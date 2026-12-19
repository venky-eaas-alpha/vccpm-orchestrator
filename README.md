# VCCPM

Cricket-style orchestration for coding agents: several teams of headless agent sessions, each team with its own
LLM account, working your repos' TODO.md backlogs behind owner approval gates. Sessions run on **Claude Code**,
**OpenAI Codex** (OpenAI models, or local open models through Ollama / LM Studio) or **Gemini CLI**, chosen per
account, and the same umpire, checks and reviews apply to all of them.

What is built but not yet validated in real use (other engines, parts of the quality pipeline, Linux and
Windows) is listed in [KNOWN_ISSUES.md](KNOWN_ISSUES.md).

| Role | Agent |
|---|---|
| Match Referee | supervisor across all teams (`vccpm scorecard --narrate`) |
| On-field Umpire | hook on every session (any engine) — blocks commits/deploys/secrets, logs every ball, holds play near usage limits |
| Third Umpire | DRS on disputed security findings (`vccpm drs`) |
| Captain | per-team owner: TODO.md → tasks → fielder briefs (`vccpm play`, `vccpm scout`) |
| Analyst | per-team documentation: pitch report (for the agents), product, architecture, devops, security, status (`vccpm analyse`) |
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
| `claude` (default) | [Claude Code](https://code.claude.com) | Claude | `vccpm login <account>` (Pro/Max subscription), or an Anthropic API key, pay as you go (see below) |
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

### Claude with an Anthropic API key (pay as you go)

Instead of a Claude subscription, a Claude account can bill an **Anthropic API key**: same Claude Code harness,
same umpire and reviews, charged per token to your Anthropic Console organisation.

1. **Create a key** in the [Anthropic Console](https://console.anthropic.com) → API keys (a dedicated key for VCCPM,
   ideally in its own workspace, so you can see and limit its spend). Set a monthly spend limit there too.
2. **Put the key in your environment, not in a file VCCPM reads.** Pick a variable name for this account:
   ```bash
   # macOS: keep it in the Keychain and export it from your shell profile (~/.zshrc)
   security add-generic-password -a "$USER" -s vccpm-anthropic -w      # paste the key when asked
   export VCCPM_ANTHROPIC_KEY="$(security find-generic-password -a "$USER" -s vccpm-anthropic -w)"
   # Linux / WSL: a secret manager, or a 0600 file sourced from your profile
   export VCCPM_ANTHROPIC_KEY="sk-ant-..."
   ```
   For the Dugout service (launchd / systemd), the variable must be in that service's environment too: add it to
   the service definition, or start the Dugout from a shell that has it (`vccpm serve`).
3. **Add the account** and give it a daily cap:
   ```bash
   vccpm account add anthropic-api --api-key-env VCCPM_ANTHROPIC_KEY --max-daily-usd 25 \
     --label "Anthropic API (pay as you go)"
   vccpm team account <team> anthropic-api       # or: vccpm team add … --account anthropic-api
   vccpm login anthropic-api                     # no sign-in needed; confirms the variable is set
   vccpm ping <team>                             # one tiny session to check the key works
   ```
   which writes, in `board.toml`:
   ```toml
   [accounts.anthropic-api]
   config_dir    = "~/.claude-accounts/anthropic-api"   # its own Claude Code profile (settings, history)
   api_key_env   = "VCCPM_ANTHROPIC_KEY"                # the variable's NAME; the key is never stored
   max_daily_usd = 25.0                                 # new sessions hold once today's cost reaches this
   ```

How it behaves:
- VCCPM passes the key to that account's Claude Code sessions only, as `ANTHROPIC_API_KEY`. Every other account
  has any `ANTHROPIC_*` variable removed from its environment, so a key exported in your shell can never bill a
  subscription team by accident (and vice versa).
- If the variable is missing, the session is refused with a message instead of falling back to another login.
- Spend: Claude Code reports each session's cost; VCCPM adds it up per account per day. At 80% of `max_daily_usd`
  you get a phone + Mac alert; at 100% new sessions on that account are held until tomorrow (raise the cap to
  continue). `vccpm scorecard --quality` shows cost per approved task.
- Subscription-only features don't apply: no 5-hour / weekly usage windows, no usage probes (they would cost
  money), no pinned sign-in email, no Dugout sign-in popup.
- Set the model per role if you want cheaper runs, e.g. in `board.toml` `[models] analyst = "claude-sonnet-5-5"`.

How the laws are enforced per engine: every engine above supports a **blocking pre-tool hook**, and VCCPM installs
its umpire there for each session: Claude `PreToolUse` (session settings), Codex `PreToolUse` (inline `-c` config),
Gemini `BeforeTool` (a per-session system settings file, which outranks user and repo settings). Codex also runs
in its `workspace-write` / `read-only` sandbox. Engines without a blocking hook (e.g. Aider, OpenCode) are not
supported, because VCCPM won't run an agent it can't referee.

**Clean sessions (Claude).** A plain `claude -p` also loads the profile's and the repo's settings files (their hooks,
permission rules, plugins), MCP servers (including a subscription's claude.ai connectors such as Gmail or Drive)
and skills. A repo's own Stop hook, for example, would then run inside a VCCPM session. With
`isolate_sessions = true` (the default) VCCPM starts Claude Code with `--setting-sources ""`,
`--strict-mcp-config` and `--disable-slash-commands`, so only VCCPM's own hooks apply. The repo's `CLAUDE.md` is
still read as project guidance; it can't override the umpire.
For Codex and Gemini this isolation isn't verified yet, so VCCPM refuses to start their sessions in a repo that has
its own `.codex/hooks.json` / `.codex/config.toml`, or a `.gemini/settings.json` with hooks or MCP servers.
Re-check it any time, for example after a Claude Code update: `vccpm check-isolation [account]` plants a repo
with its own Stop / prompt hooks, an MCP server and a CLAUDE.md, runs one tiny session per Claude account through
VCCPM's real settings, and passes only if the repo's hooks stayed out, no MCP servers or connectors were visible,
and the umpire still blocked a `git push`.
`vccpm doctor` also audits the code: every model session must start through `engines.py` (umpire hooks + isolation
flags), so a new feature can't quietly launch an agent without the shared guardrails.

Differences to know:
- Subscription usage windows (the 80/90% alerts and the hold at `stop_at`) and pinned sign-in identity are read
  from Claude Code subscription accounts only. Codex and Gemini sessions still record tokens per session; any
  account can have a `max_daily_usd` cap, which counts the cost Claude Code reports.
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

## Add your repositories (teams)

A **team** is one project: one or more repos, one account (and so one engine), its own backlog and lessons.
Each team is a file `teams/<key>.toml` (git-ignored). Create it with the CLI or by copying
`examples/team.example.toml`.

```bash
# 1. an account for the team (skip if you already have one); any engine
vccpm account add personal                                   # Claude (default)
vccpm account add openai --engine codex --api-key-env OPENAI_API_KEY
vccpm account add local  --engine codex --provider ollama --model gpt-oss:20b
vccpm account add google --engine gemini
vccpm login <account>                                        # once per account

# 2. the team: --repo is path[:git|umbrella|sandbox], repeat it; the first one is the primary repo
vccpm team add web --name "Web app" --account personal --prefix WEB \
  --repo ~/code/web-app \
  --repo ~/code/platform:umbrella \
  --repo ~/code/vendor-sdk --confirm-first vendor-sdk \
  --focus "tenant isolation, authn/authz, secrets in repo"

# 3. backlog: TODO.md in each repo (vccpm init creates missing ones)
vccpm init
vccpm scout web                 # optional: the captain proposes TODO items from the code
vccpm add web "Fix the 500 on /login when the session expired" --priority P1
vccpm doctor && vccpm ping web  # setup check + one tiny session on the team's account
```

**Repo modes** (`mode` in the team file, or `:mode` on `--repo`):

| mode | Use for | How a fielder works on it |
|---|---|---|
| `git` (default) | a normal git repo | a git worktree per task on branch `vccpm/<task>`, seeded with your uncommitted changes |
| `umbrella` | a folder holding several git repos | the task names a sub-repo (`--subrepo` / `(Repo: <dir>)` in TODO.md); worktree of that repo |
| `sandbox` | not a git repo, or no worktrees wanted | an rsync copy with a diff baseline; approving applies the patch to your folder |

**Repo options** (in the team file):

| option | Meaning |
|---|---|
| `primary = true` | default repo for `vccpm add` and for tasks other agents file |
| `confirm_before_change = true` | fielders only write a proposal; you `vccpm confirm` before anything changes |
| `todo_writable = false` | VCCPM never edits this repo's TODO.md |
| `exclude = ["old-service"]` | umbrella only: sub-repos VCCPM leaves alone (TODO items ignored, never planned, not readable by sessions) |
| `backlog = "linked"` | no backlog of its own; tasks exist only when another repo's task needs them (`vccpm add --for <task>`) |
| `checks_auto = false` / `[repos.checks]` | turn off or override the Third Man's detected test / typecheck / lint commands (package dir → commands) |
| `services = [...]` | optional, empty by default: whatever local services *your* project's tests need, e.g. `["localhost:5432"]` for PostgreSQL or `[{name = "Redis", port = 6379}]` (also allowed at team level). Leave it out if your tests need nothing running. The Third Man checks they answer before and after the run; if one doesn't, the task pauses as *Checks paused* (no fielder round, no "Fix needed"), and `vccpm recheck <task>` or **Re-run checks** in the Dugout continues once it is back |

**TODO.md format** (one per repo; headings carry the priority):

```markdown
## P1 — Important
- [ ] **Fix the 500 on /login when the session expired** (Owner: —) — repro: expire the cookie, reload
- [ ] **Add rate limiting to the public API** (Owner: —) (Repo: api-gateway) — umbrella repos name the sub-repo
## P2 — Nice to have
- [ ] **Document the deploy runbook** (Owner: —)
```
Markers: `[ ]` pending · `[~]` in progress · `[!]` blocked · `[?]` proposed · `[x]` done. Items you own
(`Owner: <your name>`) are never picked by a captain.

**Remove or change a team:** `vccpm team remove <key>` (archived to `teams/retired/`; `vccpm team restore <key>`
brings it back), `vccpm team account <key> <account>` (run it on another account, e.g. at a usage limit;
`--reset` to go back), `vccpm team list`.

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
vccpm serve --install && vccpm pair     # Dugout phone app (see "Dugout" below for Tailscale)
```
Config: `board.toml` (globals, accounts, usage, dugout) and `teams/<key>.toml` (one per team).

## Dugout: the phone app (via Tailscale)

The Dugout is a private, installable web app (iPhone and Android, no app store) for following play and acting on
it: live score, approvals, Start / Fix / Reject / DRS, the backlog, documents, usage alerts and voice. It runs on the
machine that runs VCCPM and listens on `127.0.0.1:8787` only. Your phone reaches it through **Tailscale**, a private
network between your own devices, so it is never on the public internet.

1. **Tailscale on both devices.** Install it on the VCCPM machine ([tailscale.com/download](https://tailscale.com/download))
   and on the phone (App Store / Google Play), and sign in to the **same** account (the free personal plan is enough).
   On the phone, keep the Tailscale VPN switched on.
2. **Turn on HTTPS for your tailnet, once.** Tailscale admin console → **DNS**: enable **MagicDNS** and
   **HTTPS Certificates**. Installable web apps and push notifications need HTTPS.
3. **Start the Dugout.**
   ```bash
   vccpm serve --install      # as a service: launchd (macOS) / systemd --user (Linux); or `vccpm serve` in the foreground
   ```
4. **Publish it to your tailnet only.**
   ```bash
   tailscale serve --bg 8787  # → https://<machine-name>.<your-tailnet>.ts.net
   tailscale serve status     # shows the URL
   ```
   Use `serve`, **never `funnel`**: funnel would put the Dugout on the public internet.
   The `tailscale` command must be on PATH (on macOS, turn on the Tailscale app's command-line integration).
   On Linux, run it once with `sudo`, or allow your user with `sudo tailscale set --operator=$USER`.
5. **Pair the phone.**
   ```bash
   vccpm pair                 # prints the URL and a one-time code (valid 10 minutes)
   ```
   Open the URL on the phone and enter the code. Each device gets its own token; `vccpm devices` lists them and
   `vccpm devices --revoke <id>` signs one out.
6. **Install it as an app and allow notifications.**
   - iPhone (iOS 16.4 or later): open the URL in **Safari** → Share → **Add to Home Screen**, open the Dugout from the
     home screen, then Settings → **Enable notifications**. (iOS only sends web push to home-screen apps.)
   - Android: open the URL in **Chrome** → ⋮ → **Install app** (or Add to Home screen), then Settings → **Enable notifications**.
   - Voice: tap the microphone and allow it when asked (the browser's own speech recognition).
7. **On the computer itself:** open `http://127.0.0.1:8787` and pair that browser the same way (`vccpm pair`).

Windows (WSL 2): run `vccpm serve` inside WSL and Tailscale either inside WSL or on Windows. WSL forwards its
`localhost` to Windows, so `tailscale serve --bg 8787` on Windows reaches the Dugout running in WSL.

**If the phone can't open the URL:** check that the phone's Tailscale VPN is on and on the same tailnet
(`tailscale status` on the computer should list the phone), that `tailscale serve status` shows port 8787, that HTTPS
certificates are enabled (the first visit can take a few seconds while the certificate is issued), and that the
Dugout is running (`curl -sI http://127.0.0.1:8787` on the computer).

**What reaches the phone:** every API call needs a paired-device token. Push notifications carry only team, task
and kind; details load in the app over your tailnet. Push keys (VAPID) are generated into `.secrets/` on first use.
Set `[dugout] vapid_sub` in `board.toml` to a `mailto:` you control (it identifies the sender to Apple and Google).

## Role kits: per-agent scope and skills

Every agent gets the same baseline (umpire laws, isolation, its own credentials, approval gates). On top, each role
gets a **kit**: where it may write and which skills it loads. The umpire enforces the kit, so a misplaced change is
refused with a message telling the fielder to hand it back to the captain.

| Role | May write | Skills loaded |
|---|---|---|
| cover, slip | anything in its task workspace | none |
| wicketkeeper (QA) | test files (`tests/`, `*_test.*`, `*.test.*`, `*.spec.*`, `test_*.py`, test configs) and Markdown notes (`*.md`, e.g. a known-defects list) | none |
| deep (infra) | IaC, CI and deploy files (Terraform, Helm, k8s, Docker, workflows, `*.yaml`, `*.sh`, Makefile) | none |
| gully (docs) | documentation (`*.md`, `docs/`, README, `.docx` / `.pdf` / `.pptx` / `.xlsx`, images) | docx, pdf, pptx, xlsx |
| analyst | its team library only | docx, xlsx, pdf |
| captain, scout, Short Leg, Square Leg, Third Umpire, coach, referee | nothing (read-only) | none |

- Skills come from the account's own synced Claude skills, linked into a VCCPM-owned plugin per role
  (`kits/<account>/<role>/`, git-ignored) and loaded with `--plugin-dir`. The account's other skills never load, and
  the umpire refuses any skill outside the kit, including Claude Code's built-in ones such as `schedule`.
  Computer use, browser control, deep research, memory import and the morning brief are never allowed.
- Override a kit in `board.toml`, e.g.:
  ```toml
  [roles.gully]
  skills = ["docx", "pdf"]                      # drop pptx / xlsx
  [roles.wicketkeeper]
  write  = ["**/tests/**", "**/*.test.ts"]      # globs relative to the task workspace
  ```
- Check it: `vccpm check-isolation` covers the baseline; a refused write or skill shows in `vccpm events <task>`.

## What agent sessions can't see (secrets, personal data, other teams)

An agent session runs commands on your machine as you, so VCCPM limits what it can reach. All of this is on by
default; `vccpm doctor` shows the current state and `vccpm check-isolation` tests it with a real session.

- **Environment:** sessions (and Third Man's test commands) get your environment *minus* anything that looks like a
  credential: names containing `TOKEN`, `SECRET`, `PASSWORD`, `API_KEY`, `AUTH`, `SESSION`, `CREDENTIAL`, …; cloud
  and tool prefixes (`AWS_`, `AZURE_`, `GOOGLE_`, `GITHUB_`, `GH_`, `NPM_`, `VAULT_`, `CLAUDE_CODE_`, `ANTHROPIC_`,
  `OPENAI_`, …); agent sockets (`SSH_AUTH_SOCK`, `GPG_AGENT_INFO`); and values shaped like keys or URLs with a
  password. Only the account's own key (`api_key_env`) is added back. Proxy variables are kept.
- **Files no session may read** (umpire-enforced on file tools, searches and shell commands):
  - your home credential stores and histories: `~/.ssh`, `~/.aws`, `~/.azure`, `~/.config/gcloud`, `~/.kube`,
    `~/.docker`, `~/.gnupg`, `~/.config/gh`, `~/.git-credentials`, `~/.netrc`, `~/.npmrc`, `~/.pypirc`, shell rc
    files and histories, `~/.claude*`, `~/.codex`, `~/.gemini`, browser profiles, and on macOS `Library/Keychains`,
    `Messages`, `Mail`, `Cookies`, `Safari`, `Containers`, …;
  - VCCPM's own private state: `board.toml`, the scorebook, logs, `jobs/`, `.secrets/`, `teams/`, other tasks'
    workspaces and other teams' libraries;
  - **other teams' repositories**: a session for one team can't read another team's code;
  - secret-named files anywhere (`*.pem`, `*.key`-style keystores, `.env`, `id_rsa`, `credentials.json`, …);
  - your own additions (below).
  A search over a folder that *contains* protected data (`grep -r … ~`, Grep at a repo root holding a protected
  dump) is refused too; the agent is told to search a narrower folder.
- **Files:** VCCPM keeps its folder, scorebook, logs and account profiles owner-only (mode 700 / 600), and fixes them
  on every run.
- **Telemetry:** Claude sessions run with `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` (no usage telemetry or error
  reports). Your prompts and code still go to the model provider: check each account's data-use setting (for
  Claude: claude.ai → Settings → Privacy → "Help improve Claude"), and use a Team/Enterprise or API plan where your
  client agreements require it.

Configure it in `board.toml` and per team:

```toml
# board.toml
[guard]
protected = ["~/Documents/contracts", "*details.txt", "Personal"]   # extra paths / names no session may read
env_keep  = ["NPM_TOKEN"]     # pass a secret-looking variable on purpose (e.g. a private registry for installs)
env_strip = ["MYCORP_*"]      # withhold more variables
telemetry = false             # true = let Claude sessions send telemetry

# teams/<key>.toml
protected = ["data-backup", "secrets/prod"]   # inside this team's repos: never read, never copied into workspaces
```

Entries starting with `~` or `/` are paths; a bare name or glob matches any path component (`Personal`,
`*details.txt`); `dir/sub` matches those components in a row. Team entries are also left out of sandbox workspaces.
The umpire is a rule checker, not an OS sandbox: see [KNOWN_ISSUES.md](KNOWN_ISSUES.md).

## Quality pipeline (every fielder change)
1. Fielder works in a crease with your `node_modules` / `.venv` linked in (installs into them are blocked; to add
   or upgrade a package it swaps the link for its own install in the crease, so your repo is never changed), self-checks
   (diff, package checks, each acceptance criterion) and reports per-criterion evidence.
2. Third Man runs the changed packages' checks on baseline vs change. New failures → straight back to the fielder
   once (`[vccpm] check_retries`). Before a failure counts, the checks that showed it run once more on the change
   and on the original code: one that passes the second time (flaky) or also fails on the original code
   (pre-existing) is set aside and logged (`[vccpm] confirm_regressions`). Configure per repo with `checks` / `checks_auto` (see `checks.py`). If a listed
   `services` entry (e.g. the test database) is not reachable before or after the run, the results are discarded
   and the task waits as *Checks paused* instead of being sent back.
3. Square Leg (quality) and Short Leg (security) review in parallel.
4. Umpire: critical security → blocked; high security, blocking review issue or new check failure → Fix needed;
   medium security findings get one automatic fix round (`fix_mediums`); otherwise Ready for your approval.
5. After you approve, leftover low / minor notes become a P2 "Hygiene" item in the repo's TODO.md.

Around it:
- **Pitch report** (`library/<team>/pitch.md`, written by `vccpm analyse <team> --kind pitch`): layout, exact
  build / test / lint commands, conventions and known failing checks per repo. The captain reads all of it; each
  fielder and Square Leg get their repo's section, so nobody rediscovers the basics every task.
- **No clashing work**: the captain predicts each task's files; a task waits (`clash_wait_min`) while another
  running task touches the same files, instead of both finishing and needing a merge.
- **One-at-a-time capacity**: at most `max_fielders_total` fielders run at once on the machine; others queue.
- **Cheaper docs**: `vccpm analyse` skips documents whose repos haven't changed (`--force` to redo); set
  `[models] analyst = "<model>"` to write docs with a cheaper model.
- **Measure it**: `vccpm scorecard --quality` shows per team the first-pass rate, Third Man runs that caught
  breakage, security and review findings by severity, rejections and cost per approved task.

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

## Command reference

| Area | Command | What it does |
|---|---|---|
| Setup | `vccpm init` | create profile dirs, the scorebook and missing TODO.md files |
| | `vccpm account add <name> [--engine claude\|codex\|gemini] [--provider ollama\|lmstudio] [--api-key-env VAR] [--max-daily-usd N] [--model M]` | add an account (`--api-key-env` on a Claude account = pay-as-you-go API key); `account list` / `account remove` |
| | `vccpm login <account>` | sign the account's own profile in |
| | `vccpm doctor` · `vccpm ping [team]` · `vccpm usage [--refresh]` · `vccpm check-isolation [account]` | check setup · one tiny session per team · subscription usage (Claude) · prove sessions keep repo hooks / MCP out |
| Teams | `vccpm team add/remove/restore/list/account` | manage teams (see above) |
| Backlog | `vccpm add <team> "title" [--priority P0\|P1\|P2] [--repo key] [--subrepo dir]` | add a task to a team's TODO.md |
| | `vccpm scout <team>` · `vccpm sync` | captain proposes TODO items from the code · re-read TODO.md files |
| Play | `vccpm play <team\|all> [--plan-only] [--task ID] [--goal "…"]` | captain picks tasks and writes briefs (waits for your go) |
| | `vccpm plan [team]` · `vccpm go <task…> \| --team <team>` | what is planned · start fielders |
| | `vccpm tasks [team]` · `vccpm show <task>` | list tasks · detail, brief, diff, findings |
| Review | `vccpm approve <task> [--diff] [--accept-high]` | review the change, then apply / commit / push + PR (asks before each) |
| | `vccpm fix <task>` · `vccpm reject <task>` · `vccpm refresh <task>` | back to the fielder · back to the captain · merge onto newer code and re-review |
| | `vccpm recheck <task>` | re-run the Third Man and both reviews on the work as it is (after a paused check, or a flaky one) |
| | `vccpm confirm <task>` | allow a proposed change in a confirm-first repo |
| | `vccpm hold <task>` · `vccpm release <task>` | park a task / let captains pick it again |
| Security | `vccpm review <task\|team>` · `vccpm findings` · `vccpm drs <finding>` | Short Leg review or full sweep · open findings · Third Umpire appeal |
| Learning | `vccpm coach <team>` · `vccpm lessons list\|add\|retire\|approve` · `vccpm feedback <task> "…"` | the Coach's lessons and your feedback |
| Docs | `vccpm analyse <team\|all> [--kind pitch,…] [--force]` | Analyst refreshes `library/<team>/` (only what changed) |
| Watch | `vccpm scorecard [--narrate] [--quality]` · `vccpm umpire` · `vccpm events` | score (or quality view) · stalls and denials · ball-by-ball log |
| Phone | `vccpm serve [--install]` · `vccpm pair` · `vccpm devices [--revoke ID]` | Dugout app server · pair a phone · paired devices |
| Recovery | `vccpm resume <team>` · `vccpm stale-check` · `vccpm clean <task>` | continue after a usage hold · mark out-of-date changes · remove a task's workspace |

Every command has `--help`. Nothing is committed, pushed or applied without `vccpm approve` and your "y".

## License

VCCPM is **source-available for noncommercial use** under the [PolyForm Noncommercial License 1.0.0](LICENSE)
(see also [NOTICE](NOTICE)). Personal use, research, education, hobby projects and use by charitable, educational,
public-research and government organisations are permitted. Any commercial use, including using VCCPM inside a
business or selling services built on it, needs a separate licence from the copyright holder: open an issue to ask.
Because it restricts commercial use, this is not an OSI "open source" licence.
