# 0018: Retries for network blips, and no syncing from a partial scan

Date: 2026-11-28. Status: accepted.

## What happened

Scan 13, the first after the Jellyfin 12.4 update, printed `FAILED - GET /Items failed:
[Errno 11001] getaddrinfo failed` for 81 user requests. The update was not the cause:
`getaddrinfo` is Windows failing to resolve the server's hostname, so those requests never
left the PC. The movie pass and the first 40 users of *Shows* had already succeeded on
12.4; name lookups for the public domain then failed for the rest of the scan. `jft check`
ran clean against 12.4.0 minutes later.

The coverage rules held: the shows run was saved as partial, failed users kept their old
rows, nothing was marked missing. But the findings built from that scan were mostly
`insufficient_data`, and `jft collection` run from them would have planned to remove every
show from Leaving Soon, behind one confirmation prompt.

## What changed

**Retries** (`jft.http.get_with_retry`, used by the Jellyfin, Radarr and Sonarr clients'
GETs): a request that gets no answer at all (`httpx.TransportError`: DNS failure, refused
connection, timeout) is retried after 2, 10 and 30 seconds. An HTTP error status is an
answer and is not retried. Writes are never retried. After three requests in a row have
used every retry, the client stops waiting and fails further requests at once until one
succeeds, so a server that is really down costs two minutes, not an hour.

**Guard** (`_require_complete_scan` in the CLI): `jft mark`, `jft mark --kind seasons` and
`jft collection` refuse to run when the scan they would act on is partial, and say to
rescan. `--dry-run` still shows the plan, with a warning; `--allow-partial` proceeds.

**Undecided stays put.** The season marks already left `insufficient_data` seasons alone
(0014). The same now holds for the other two syncs: `plan_tags` does not remove a Radarr
tag from a movie that is undecided, and `plan_collection` does not remove an undecided
movie, season or series (a series with no judged season) from the collection. Each plan
reports how many it held. So even with `--allow-partial`, "could not tell" never undoes a
mark.

| Decision | Instead of | Why |
|---|---|---|
| Retry in our own loop with long waits | `httpx.HTTPTransport(retries=3)` | httpx's built-in retries back off for about a second in total; the dropout lasted minutes. Ours is also testable against the fake server. |
| Retry only GETs, only transport errors | Everything | A GET is safe to repeat; a write that timed out may have landed. A 500 is the server speaking, and repeating it helps nobody. |
| A give-up circuit per client | Retry every request forever | 132 requests x 42 s of waiting is an hour and a half against a dead server. |
| Refuse on partial, with an override | Only warn | The prompt is one keystroke; a sync from mostly-undecided findings is almost never what the owner wants. |
| Undecided never removes | Rely on the guard alone | The guard has an override, and a single permanently failing user would otherwise make every run a mass removal. |
| The repo-policy test stops pinning values | Updating it on every knob turn | `policy.yaml` is the owner's to tune; the test now checks that it loads and that the windows relate sensibly. |

## Not done

Pointing `JELLYFIN_URL` at the server's LAN address would take public DNS out of a scan run
from home; that is a line in `.env`, the owner's to change.
