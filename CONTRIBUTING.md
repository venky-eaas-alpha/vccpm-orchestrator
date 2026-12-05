# Contributing to VCCPM

- `main` is protected: only the maintainer merges into it. Work on a branch (or a fork) and open a pull request.
- Branch names: `feat/<short-name>`, `fix/<short-name>`, `docs/<short-name>`.
- Keep pull requests focused; describe what changed and how you tested it.
- Never commit personal configuration or runtime state. `.gitignore` is a whitelist: only the framework's code,
  role prompts, the Dugout app and `examples/` are tracked. Your `board.toml`, `teams/`, `.secrets/`, `library/`,
  `scorebook.db`, `worktrees/`, `jobs/` and logs stay local. If you add a new framework file, add it to the
  whitelist in `.gitignore` explicitly.
- No real account emails, tokens, hostnames, client names or repo paths in code, prompts or examples: use
  placeholders like `you@example.com` and `~/code/example-app`.
- VCCPM is licensed under the PolyForm Noncommercial License 1.0.0. By contributing, you agree that your
  contribution is provided under the same licence and that the maintainer may also license it commercially.
- A new engine must support a blocking pre-tool hook so the umpire can enforce the rules (see `engines.py`).
