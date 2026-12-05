# VCCPM

Cricket-style agent orchestration over Claude Code: several teams of headless Claude Code sessions,
each with its own Claude account, working your repos' TODO.md backlogs behind owner approval gates.

| Role | Agent |
|---|---|
| Match Referee | supervisor across all teams (`vccpm scorecard --narrate`) |
| On-field Umpire | hook on every session — blocks commits/deploys/secrets, logs every ball, holds play near usage limits |
| Third Umpire | DRS on disputed security findings (`vccpm drs`) |
| Captain | per-team owner: TODO.md → tasks → fielder briefs (`vccpm play`, `vccpm scout`) |
| Analyst | per-team documentation: product, architecture, devops, security, status (`vccpm analyse`) |
| Fielders | cover (features) · slip (bugs) · wicketkeeper (QA) · deep (infra) · gully (docs) |
| Short Leg | security review gate on every diff — critical = PR blocked + phone alert |
| Third Man | automatic checks (no LLM): runs each changed package's test / typecheck / lint on the baseline and on the change — only NEW failures count, one automatic fix round (`checks.py`) |
| Square Leg | code-quality review of every diff: correctness, tests, each acceptance criterion, scope — blocking issues send the task back |
| Coach | learning loop: turns findings, umpire denials, rejections, feedback and retries into lessons every role reads (`vccpm coach`, `vccpm lessons`) |

Setup (macOS, Python 3.11+, Claude Code CLI on PATH)
```bash
git clone <this repo> vccpm && cd vccpm
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp examples/board.example.toml board.toml        # globals + your Claude accounts (git-ignored)
mkdir -p teams && cp examples/team.example.toml teams/<key>.toml   # one file per team (git-ignored)
vccpm login <account>                            # signs each account's own profile in (never ~/.claude)
# optional A2A intake service: fill the template and load it
sed -e "s#__VCCPM_HOME__#$PWD#g" -e "s#__HOME__#$HOME#g" launchd/ai.vccpm.a2a.plist.template > ~/Library/LaunchAgents/ai.vccpm.a2a.plist
```
Everything that is yours stays out of git: `board.toml`, `teams/`, `.secrets/`, `library/` (team docs and lessons),
`scorebook.db`, `worktrees/`, `jobs/`, logs. `.gitignore` is a whitelist, so new runtime files are ignored by default.

Quick start
```bash
export PATH="$PWD/bin:$PATH"
vccpm doctor && vccpm usage --refresh   # setup + subscription usage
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

Quality pipeline (every fielder change)
1. Fielder works in a crease with your `node_modules` / `.venv` linked in (installs are blocked), self-checks
   (diff, package checks, each acceptance criterion) and reports per-criterion evidence.
2. Third Man runs the changed packages' checks on baseline vs change. New failures → straight back to the fielder
   once (`[vccpm] check_retries`). Configure per repo with `checks` / `checks_auto` (see `checks.py`).
3. Square Leg (quality) and Short Leg (security) review in parallel.
4. Umpire: critical security → blocked; high security, blocking review issue or new check failure → Fix needed;
   otherwise Ready for your approval. At most `max_fielders_total` fielders run at once on the Mac.

Learning loop (Coach)
- Signals: Short Leg findings, umpire denials, rejections + `vccpm feedback` notes, retries/maidens/timeouts,
  DRS verdicts, and `lessons` fielders report in their result JSON.
- Before each `play` (when there are ≥ `[coach] min_signals` new signals) the Coach clusters them into
  lessons: new / reinforce / sharpen / retire. Owner lessons rank first and only you can retire them.
- Lessons go into captain briefs (as acceptance criteria), fielder and proposal prompts, and Short Leg reviews,
  filtered by role and repo. A mistake repeated after its lesson was in the prompts counts as a *repeat*;
  at 3 you get a phone alert suggesting a hard guardrail (umpire rule, test, lint).
- Things only you can change (umpire false positives, TODOs worth adding) come back as Coach suggestions.

A2A endpoint (other agents → VCCPM)
- `a2a.py` serves the Agent2Agent protocol (v0.3 JSON-RPC) on `http://127.0.0.1:8790` (LaunchAgent `ai.vccpm.a2a`,
  log `a2a.log`). Agent card: `/.well-known/agent-card.json`. Bearer token in `.secrets/a2a_token` (0600).
- Skills: `team-stack-profiles` (each team's stack from its repos, via `stack.py`, cached in `library/<team>/stack.json`)
  and `security-finding-intake` (files a P0/P1 task in the team's TODO.md **on hold** → A2A state `input-required`).
- Nothing is worked on until you `vccpm release <task>` (or Release in Dugout); the captain plan → `go` gate still applies.
  Repos with `todo_writable = false` / `backlog = "linked"` are never written — the task goes to the team's primary repo.
- Example client: a news/vulnerability radar agent hands over findings that match a team's stack.
