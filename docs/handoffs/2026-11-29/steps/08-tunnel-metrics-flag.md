# 08 — Tunnel metrics flag

FACT: `cloudflared` 2026.9.1 exits with `flag provided but not defined: -metrics` when `--metrics` is placed after the `run` subcommand. The 29 Nov supervisor restart used that order. Each launch died, the public URL stayed on Cloudflare error 1010 for a non-browser client, and the named tunnel was not serving.

Change: pass `--metrics`, `--protocol` and `--no-autoupdate` to the `tunnel` command, before `run`. `--token-file` stays after `run`.

Review: Codex `codex exec -m gpt-6.1-sol -s read-only -c approval_policy=never --ephemeral`. Verdict: NO NEW FINDINGS.

Constants: none. The metrics address `127.0.0.1:20241` is the existing supervisor port, not a tenant value.
