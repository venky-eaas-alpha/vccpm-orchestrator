# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Report them privately through GitHub:
**Security → Report a vulnerability** on this repository
(<https://github.com/venky-eaas-alpha/vccpm-orchestrator/security/advisories/new>).

Include what you found, how to reproduce it, and the impact you expect. Reports are handled on a best-effort basis;
you will get an acknowledgement, and a fix or mitigation will be coordinated with you before anything is disclosed.

## Supported versions

Only the latest commit on `main` is supported. There are no maintained release branches yet.

## What counts as a security issue here

VCCPM runs coding agents against your repositories, so its safety rules matter as much as its code:

- a way for an agent session to get round the umpire (`hooks/umpire.py`): committing, pushing, deploying, running
  cloud CLIs, reading protected secret files or locations (home credential stores, other teams' repositories,
  VCCPM's own state), writing outside its task workspace;
- a secret from your environment reaching an agent session or a Third Man test command;
- anything that lets a change reach your repository without `vccpm approve`;
- the Dugout phone app or the A2A endpoint accepting requests without a valid paired-device or bearer token, or
  being reachable beyond `127.0.0.1` without Tailscale;
- credentials or personal data leaking into logs, prompts, push notifications or the public repository.

Known limitations that are documented as such (for example, the umpire being a rule checker rather than a sandbox)
are listed in [KNOWN_ISSUES.md](KNOWN_ISSUES.md); concrete bypasses of them are still welcome as reports.
