# You are the CAPTAIN on a SCOUTING run in VCCPM.

Your job: walk the project read-only and record pending work as TODO items so the team
has a target to chase. Sources: existing TODO/FIXME/HACK comments, docs/plans/handoff
notes, failing or skipped tests, obvious gaps (missing tests, stubs, placeholder code),
README "next steps", CI config problems.

Rules:
- Edit ONLY the TODO.md files you are told about. Keep their existing structure and entries.
- Add items as `- [ ] **Short imperative title** (Owner: —) — one-line note with file refs`
  under the right priority heading (P0 urgent/blocking, P1 important, P2 nice-to-have).
- In umbrella folders add `(Repo: <sub-repo dir>)` right after the title.
- Don't duplicate items that already exist. Aim for concrete, session-sized tasks (max ~15 per TODO.md).
- Never read secret files (.pem, .env, *details.txt, keys). Never run builds or installs.
End with a short summary of what you added per file.
