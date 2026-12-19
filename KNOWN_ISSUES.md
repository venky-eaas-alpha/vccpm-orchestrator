# Known issues and unvalidated areas

VCCPM is developed and used daily on **macOS with Claude Code**. Everything below is built and has been tested
only in the way stated, not yet in real use. If you try one of these, please open an issue with what happened
(command, engine, OS, and the relevant lines from `vccpm events <task>` or the session log).

_Last reviewed: 2026-12-05_

## Known bugs and limitations
- **The umpire is a rule checker, not a sandbox.** It inspects each command and file path before a tool runs
  (commits, pushes, deploys, cloud CLIs, secret files, writes outside the workspace, uncapped test runs). An agent
  could still get round a pattern, for example by writing a script that runs a forbidden command, or by calling git
  or a cloud API from a language runtime. What actually protects you is the per-task workspace, nothing reaching
  your repo without `vccpm approve`, and (on Codex) its sandbox. Don't leave credentials in the environment that
  sessions should not use. Secret-file rules only fire for files that exist.
- **Parallel work on one repo can go out of date.** A task that finishes against older code shows "Out of date" and
  needs Refresh before approval. Clash-aware ordering reduces this but does not remove it.
- **One automatic round each.** The Third Man's automatic fix round and the medium-finding round run at most once
  per task, not once per Fix you request.
- **Hygiene items pile up.** Each approved task with leftover low/minor notes adds its own P2 "Hygiene" TODO item.
- **Renaming a TODO item makes a new task.** Task ids are hashes of the repo and the normalized title, so editing a
  title in TODO.md creates a new task id; the old one stays in the scorebook.
- **`vccpm play --plan-only` still runs a captain session** (it uses subscription usage), it only skips batting.
- **Usage refresh costs a little.** For Claude accounts the Dugout runs a tiny probe session per account every
  `refresh_minutes` to read the usage windows.
- **The Third Man borrows the workspace.** To run the baseline checks it briefly resets the task workspace to the
  original code and then restores the fielder's version. Nothing else in VCCPM reads the workspace at that moment;
  build output that git ignores stays in place between the two runs.
- **Umbrella tasks need a sub-repo.** If the captain plans an umbrella-repo task without one, the task is blocked at
  workspace setup and has to be planned again.
- **Long pitch reports are cut.** Each prompt gets at most about 4,000 characters of a repo's pitch report.
- **Restart the Dugout after updating VCCPM.** Approvals, Fix and Refresh started from the phone run inside the
  Dugout server process, which keeps the code it started with until restarted (`vccpm serve --install` again, or
  `launchctl kickstart -k gui/$(id -u)/ai.vccpm.dugout` on macOS). Check that no task is batting before restarting.
- **One machine.** The scorebook is a local SQLite file; running VCCPM for the same teams on two machines at once is
  not supported.

### Fixed recently (2026-12-05)
- The Third Man crashed on sandbox-mode repos (their workspace has no git commit to reset to), leaving the task
  stuck at "batting" with nothing running.
- Square Leg and Short Leg, reviewing in parallel, could collide on the workspace's git index (`index.lock`).
  Git operations on a workspace now take turns, and a busy index lock is retried.
- A "Ready for approval" notification was sent just before the medium-finding fix round started.
- `vccpm play --task ""` (an empty task id) planned every pending task; it is now refused.
- `vccpm play --task <id>` with an unknown id started a captain session anyway; it now stops with a message.
- `vccpm account remove` left an extra blank line in `board.toml`.
- `vccpm analyse` could skip the security document when only the findings had changed; security and status are now
  always refreshed.
- The umpire missed cloud CLIs, ssh and sudo inside quoted commands such as `bash -lc 'aws …'`.
- (2026-12-08) A TODO item naming two sub-repos of an umbrella folder (`Repo: a, b`) was planned as one task and
  only failed when it started ("umbrella task needs a valid sub-repo"), showing as a wicket. It is now refused at
  planning time with a message, and the captain splits such items into one task per sub-repo (the original is
  retired). The captain also no longer briefs package installs, which fielders can't do (dependencies are linked
  from your repo); it skips them with the exact command for you to run.
- (2026-12-19) Dependency upgrades (e.g. a CVE fix that needs a newer driver) were skipped as "needs the owner to
  run …", because fielders could not install into the dependencies linked from your repo. A fielder now gives its
  crease its own install (`rm` the link, `npm ci`, then the upgrade) and the umpire allows installs there; it still
  blocks installs into a linked copy, global/user installs, pip outside the crease's venv, and `rm` through a link
  into your repo (`rm -r node_modules/`). The Third Man's baseline run puts your repo's packages back so an upgrade's
  breakage counts as a new failure, and `vccpm approve` prints the command to sync your own installs (`npm ci`).
  Codex fielders get network access in their sandbox so the install can reach the registry.
- (2026-12-09) A slow or flaky test that happened to pass in the cached baseline run but failed in the change's run
  counted as a new failure ("Fix needed"), even when it failed the same way on the original code. The Third Man
  now re-runs the checks with new failures on both sides and keeps only the failures that hold up.
- (2026-12-09) When a service the tests need (a local database, cache or queue) was not running during the Third Man's run,
  every test that uses it counted as a new failure. The task came back as "Fix needed" although the reviewers
  approved it, and each fix round sent the fielder back for nothing. List such services in the team file
  (`services`): the checks now pause the task as *Checks paused* while one is down, and `vccpm recheck` (or
  **Re-run checks** in the Dugout) re-runs the checks and reviews without a fielder round.
- (2026-12-08) The Wicketkeeper's tests-only scope refused the Markdown note (e.g. `docs/known-defects.md`) that
  usually goes with a test fix; it may now change `*.md` as well.
- (2026-12-07) The Dugout's static-file handler used a string-prefix path check, so `/../dugout.log` and
  `/../dugout.py` were served without pairing to anyone who could reach the Dugout URL (on a Tailscale setup, your
  own tailnet devices). It now resolves the path and requires it to be inside the app folder.
- (2026-12-07) Agent sessions inherited every environment variable of the shell or service that started VCCPM
  (including SSH agent sockets and tokens), and could read home credential stores and other teams' repositories.
  Both are now guarded (README → What agent sessions can't see).

## Engines other than Claude Code

### Codex engine (`engine = "codex"`)
Tested with documented output formats and a stand-in `codex` binary that calls the umpire hook. **Not yet run
against a real Codex CLI.**
- The umpire is attached through inline `-c hooks.PreToolUse=[…]` config and `--dangerously-bypass-hook-trust`.
  Hook input is assumed to carry `cwd`, `tool_name` and `tool_input` as documented; if `cwd` is missing the umpire
  falls back to the task workspace.
- Results are read from the `--json` event stream (`item.completed` agent messages, `turn.completed` usage).
  Event or field renames in a newer Codex release would break the parser in `engines.py`.
- Codex's `workspace-write` sandbox may refuse writes outside the task workspace that tests make through linked
  dependency folders (for example a cache inside a linked `node_modules`).
- Local models (`provider = "ollama"` / `"lmstudio"`, i.e. `--oss --local-provider …`) are untested. Smaller local
  models may not follow the role prompts' JSON report format, which VCCPM needs to read the result.
- `vccpm login <account>` runs `codex login` with the account's own `CODEX_HOME`; untested.

### Gemini engine (`engine = "gemini"`)
Tested with the documented settings and a parser fed sample events. **Not yet run against a real Gemini CLI.**
- The umpire is attached as a `BeforeTool` hook in a per-session system settings file passed with
  `GEMINI_CLI_SYSTEM_SETTINGS_PATH`. Gemini runs hooks in a sanitized environment, so the session's `VCCPM_*`
  values are written into the hook command itself.
- Sessions run with `--approval-mode yolo` and `GEMINI_SANDBOX=false`; the umpire and the per-task workspace are the
  boundary. Read-only roles also exclude `write_file` and `replace`.
- The `stream-json` field names for assistant text and token stats are parsed defensively; token counts may show as
  zero if they differ.
- Sign-in with a Google account needs one interactive `gemini` run with the account's `GEMINI_CLI_HOME`.

### Claude with an Anthropic API key
Built and unit-tested (key passed only to its own account, stray keys removed from every other account, missing key
refused, daily cap holds at 100% with an alert at 80%). **Not yet run with a real API key.** The daily cap counts
the cost Claude Code reports at the end of each session, so a single long session can overshoot it; keep a spend
limit on the Anthropic Console side as well.

### Role kits
Verified end to end with a real Gully session: a built-in `schedule` skill was refused, the kit's `docx` skill
loaded. Limits: write scopes are checked on the file tools (Edit, Write, Codex patches, Gemini writes); a shell
command that writes a file (`sed -i`, `>`) is only covered by the general rules and the fielder prompts. Skills load
for Claude accounts only. Scopes are glob lists, so an unusual layout may need a `[roles.<role>] write` override.

### Session isolation
- **Claude:** verified on Claude Code 2.1 with planted repo hooks, a planted MCP server and a CLAUDE.md: with
  `isolate_sessions` the repo's and profile's hooks no longer run, no MCP servers or connectors load, and VCCPM's
  umpire still blocks. The repo's `CLAUDE.md` still loads; the only switch that skips it (`--bare`) also ignores
  subscription sign-ins.
- **Codex (unverified, guarded):** VCCPM passes `--dangerously-bypass-hook-trust` so its own inline hooks run. That
  could also let hooks from a repo's `.codex/hooks.json` or `.codex/config.toml` run without the usual trust prompt.
  Until this is verified, VCCPM **refuses** to start a Codex session when the workspace (or a parent up to the git
  root) has either file; the task is marked blocked with the file named. The account's own `config.toml` (MCP
  servers, profiles) still loads: keep that profile minimal.
- **Gemini (unverified, guarded):** VCCPM's per-session system settings take precedence, but a repo's
  `.gemini/settings.json` could add hooks or MCP servers alongside VCCPM's. VCCPM **refuses** a Gemini session when
  that file defines `hooks` or `mcpServers` (other settings are fine).

### Secret and personal-data guard
Verified with `vccpm check-isolation` (a planted secret variable and a planted protected file, both kept out of a
real Claude session; with the variable deliberately let through, the check fails) and umpire unit tests. Limits:
- The umpire inspects tool calls; it is not an OS sandbox. It resolves `~`, `$HOME`, symlinks, `cd ~ && cat
  .kube/config` and home paths inside quoted code, but a command that builds a path at runtime (string
  concatenation, base64) could still read a protected file. Report such bypasses (SECURITY.md).
- Codex hooks only see shell commands; Gemini file tools are covered by name. The guard is verified for Claude only.
- Commands that read many files without being "searches" (e.g. a script walking `..`) are only covered when a
  protected path appears in the command.
- `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` is set for agent sessions, not for `vccpm login`, so sign-in and
  skill sync behave as usual. Not yet observed over a long period: whether it changes anything else in headless runs.
- Proxy variables are passed through even when they carry a password (sessions need them to reach the model).

### Features that work with Claude subscription accounts only
- Subscription usage windows (5-hour / weekly), the 80/90% alerts, the hold at `stop_at` and auto-resume after a
  reset come from Claude Code's rate-limit events. Codex and Gemini accounts are never held for usage.
- Pinned sign-in identity (`email` on an account) is checked for Claude accounts only.
- The Dugout's remote sign-in popup signs in Claude accounts only; other engines are signed in on the machine.
- Session cost (`$/done` in `vccpm scorecard --quality`) is only reported by Claude Code.

## Quality pipeline
Each part below was tested on throwaway repos and synthetic data, and the whole pipeline has run end to end on
**one** real task so far (a Python repo in sandbox mode: Third Man with pytest, Square Leg and Short Leg in parallel,
the medium-finding fix round). Expect tuning as more tasks run, especially on JavaScript / TypeScript repos.
- **Third Man (automatic checks).** Command detection covers `package.json` scripts (typecheck, lint, test with
  jest / vitest / others), pytest with a repo `.venv`, and Go (`go vet`, `go test`). Java / Gradle / Maven, .NET,
  Rust and other stacks need explicit `[repos.checks]` commands. New failures are found by parsing jest, vitest,
  pytest, go, tsc and eslint output; for other tools only pass/fail is compared. The baseline run roughly doubles
  test time for the first round of each task (results are cached for later rounds).
  When new failures show up, the checks that produced them run twice more (change and original code) to confirm
  them, which adds that much time to such rounds.
- **Square Leg (quality review).** The prompt and verdict handling are new; how strict its "blocking" calls are in
  practice is unknown. Every unmet acceptance criterion counts as blocking.
- **Medium-finding fix round** (`fix_mediums`). Runs once per task: if the reviewers find new medium issues in the
  fixed code, the task still comes to you with them open, for you to decide.
- **Clash-aware ordering.** Depends on the captain's predicted `files`; tasks only wait for *running* tasks on the
  same files, not for finished tasks waiting for approval (those still need Refresh if they clash).
- **Hygiene items** after approval and **incremental Analyst** runs (repo fingerprints: git HEAD and status, or
  newest file time for sandbox repos) were tested on sample data only.
- **Pitch reports** are only as good as the Analyst's last run; they refresh when the repos change and you run
  `vccpm analyse <team> --kind pitch`.

## Workspaces
- Dependency folders (`node_modules`, `.venv`, `venv`) are symlinked from your repo into each task workspace and
  kept out of patches. Tools that resolve real paths can behave differently from a normal checkout.
- A Python package installed in editable mode from your repo can make a fielder's own test runs import your repo's
  code instead of the workspace's. The Third Man puts the workspace's `src/` first on `PYTHONPATH`; fielders are not
  forced to.

## Platforms
- **Linux:** the systemd user unit written by `vccpm serve --install`, `notify = "linux"` (notify-send) and the
  install steps in the README are untested.
- **Windows (WSL 2):** the instructions are untested, including reaching the Dugout through Tailscale on Windows
  while it runs inside WSL.
- **A2A intake service:** only a launchd template is provided; on Linux run `a2a.py serve` under your own service.
