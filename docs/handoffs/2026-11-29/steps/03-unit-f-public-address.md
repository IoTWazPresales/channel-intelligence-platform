# Unit F — public address

- **Status:** Supervisor change is in this commit. Not deployed. The running supervisor is still the previous script until it is restarted after deploy.
- **Branch:** `feat/n0074-supervisor-20261129`
- **Worktree:** `.worktrees/n0074-supervisor-20261129`

## What was already true

A named `cloudflared tunnel run --token-file` is up, metrics `/ready` 200. A quick tunnel is also up. The public host with a browser user agent: `/login` 200, `/api/v1/auth/me` 401, `/docs` `/redoc` `/openapi.json` 404. None of those responses had a Location pointing at localhost. An empty user agent is rejected by Cloudflare with error 1010. The Cloudflare API token file is not on disk, so the Worker was not redeployed.

## What this commit changes

The supervisor uses the named tunnel when `%LOCALAPPDATA%\cloudflared\cip-public.token` exists, and a quick tunnel only when that file is missing. It does not install a Windows service. The public host is the one line in `cip-public.origin`. While the named tunnel is up, the supervisor stops a quick tunnel. The token file was copied to that stable path from the existing untracked file. It is not in git.

`infra/cloudflare/cip-public.example.mjs` is the Worker shape: block `/docs`, `/redoc` and `/openapi.json`, set the forwarded headers, and rewrite a Location that points at loopback. That Location rewrite is not in the deployed Worker. Redeploy is unproven until an API token is present.

## Proof still to run

Restart the supervisor after this script is the one the primary checkout runs. Confirm the named tunnel is adopted, the quick tunnel is stopped, and the public checks above still pass.
