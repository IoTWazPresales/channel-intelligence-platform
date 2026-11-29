# Public host

**Host:** `https://cip-public.cursorclaudemcp.workers.dev`
**Checked:** 29 Nov 2026, evening SAST, in Edge.
**Live checkout at the check:** `f78682443950eed544d4bd84ffc4fefb696a1489`
**Web build:** `kIF7P8KGc65lis50EOqeF`, produced from `ee76ef99c89138733acb538deef6bce791a50627`.

The host is the named tunnel. The token file and the one-line origin file stay under `%LOCALAPPDATA%\cloudflared\`. They are not in git.

## Unauthenticated

| Request | Result |
|---|---|
| `GET /login` | 200, heading "Channel Intelligence" |
| `GET /api/v1/auth/me` with no token | 401 |
| `GET /docs` | 404, not an API document |
| `GET /redoc` | 404, not an API document |
| `GET /openapi.json` | 404, not an API document |

A client with no browser user agent receives Cloudflare error 1010. That is the edge rejecting the client. It is not the login page being down.

## Signed in, 1280×800

Dark background `rgb(20, 22, 26)`. Light background `rgb(243, 245, 247)`. Every page below rendered h1 at 27px / weight 650 in both themes.

| Screen | Path | What was on screen |
|---|---|---|
| Dashboard | `/brief` | h1 "Dashboard" |
| Promotion planner | `/promotions` | h1 "Promotion planner" |
| CPOR cases | `/commercial-planner/cpor-cases` | h1 "Promotions & Funding", tab "Case book" |
| Settings | `/settings` | h1 "Administration", tab "Settings" |
| Monitored listings | `/listing-capture?tab=registry` | tab "Monitored listings" |
| Discover sites | `/listing-capture?tab=discovery` | tab "Discover sites", discovery workspace present. No run was active, so the running-status line and the shell button were absent. |
| Targets | `/dashboards/targets` | h1 "What does good look like?", title field and preview present. The form was not submitted. |

`/dashboard` timed out at the connection on both passes. The dashboard screen that loaded is `/brief`.

## Supervisor restart

The first restart, on the script that placed `--metrics` after `run`, did not restore this host within 2 minutes. `cloudflared` 2026.9.1 exited on that flag. The second restart, after `f7868244`, answered `GET /login` 200 in Edge at about 60 seconds. Local API `/health` 200 and local `/login` 200. Migration 0067 was not applied.
