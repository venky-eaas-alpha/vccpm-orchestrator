# Known issues and unvalidated areas

VCCPM is developed and used daily on **macOS with Claude Code**. Everything below is built and has been tested
only in the way stated, not yet in real use. If you try one of these, please open an issue with what happened
(command, engine, OS, and the relevant lines from `vccpm events <task>` or the session log).

_Last reviewed: 2026-12-05_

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

### Features that work with Claude accounts only
- Subscription usage windows (5-hour / weekly), the 80/90% alerts, the hold at `stop_at` and auto-resume after a
  reset come from Claude Code's rate-limit events. Codex and Gemini accounts are never held for usage.
- Pinned sign-in identity (`email` on an account) is checked for Claude accounts only.
- The Dugout's remote sign-in popup signs in Claude accounts only; other engines are signed in on the machine.
- Session cost (`$/done` in `vccpm scorecard --quality`) is only reported by Claude Code.

## Quality pipeline
Each part below was tested on throwaway repos and synthetic data. **None has been through a real fielder task
yet**, so expect tuning after the first runs.
- **Third Man (automatic checks).** Command detection covers `package.json` scripts (typecheck, lint, test with
  jest / vitest / others), pytest with a repo `.venv`, and Go (`go vet`, `go test`). Java / Gradle / Maven, .NET,
  Rust and other stacks need explicit `[repos.checks]` commands. New failures are found by parsing jest, vitest,
  pytest, go, tsc and eslint output; for other tools only pass/fail is compared. The baseline run roughly doubles
  test time for the first round of each task (results are cached for later rounds).
- **Square Leg (quality review).** The prompt and verdict handling are new; how strict its "blocking" calls are in
  practice is unknown. Every unmet acceptance criterion counts as blocking.
- **Medium-finding fix round** (`fix_mediums`). The code path has not been exercised end to end.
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
