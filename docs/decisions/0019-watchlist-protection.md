# 0019: A named user's watchlist protects

Date: 2026-11-29. Status: accepted (owner).

## The request

"Make a policy where if it is on the watchlist of specific people then don't mark it for
deletion. Like if I put in Noah then it won't mark for deletion the stuff that is on Noah's
watchlist."

## Where a watchlist lives on this server

Jellyfin (12.4.0 here) has no watchlist of its own. A read-only probe found no watchlist
endpoint and no watchlist playlist or collection; it did find that
`GET /Items?userId=...&filters=Likes` returns 40 movies and series for noah (86 Eighty-Six,
Attack on Titan, A Beautiful Mind, Community, ...) while his favourites are 14 unrelated
episodes. The *Jellyfin Enhanced* / *Jellyfin Tweaks* plugins installed on the server keep
their watchlist in that per-user **Likes** flag. So: watchlist = liked items.

## What changed

- Policy key `protect_watchlist_users`: a list of Jellyfin usernames (any case) or user
  ids. Empty by default, which switches the rule off.
- `JellyfinClient.liked_items(user)` and `jft/watchlist.py`: the scan makes one light
  request per enabled user and stores the result in `watchlist_items` (migration 0008).
  Every user's list is stored, so adding a name to the policy takes effect on the next
  report without a rescan.
- Both fact loaders carry `watchlisted_by` (only users the policy names). Rule `watchlist`
  in both rule sets, right after the keep rules and keep tags and before everything else:
  category protected, so no mark, no Leaving Soon entry, and an existing mark comes off on
  the next run.
- For shows: a watchlisted **series** holds every season; a watchlisted season or episode
  holds its own season.
- `jft scan` prints `Watchlist: protecting noah 40 item(s)` and warns when the policy names
  a user that does not exist.

| Decision | Instead of | Why |
|---|---|---|
| Named users only | Everyone's watchlist | The owner's request; 66 users' lists would protect far more than intended. The list is the knob. |
| Fetch and store every user's list | Only the named users' | One cheap request each; changing the policy then needs no rescan, and the report could show counts later. |
| A failed watchlist request keeps the previous rows and does not make the scan partial | Treating it as a coverage gap | A watchlist only ever protects. Stale protection is the safe direction; the scan says whose list could not be read. |
| Rows are replaced per user, not kept as history | `missing_since` on each row | The table is current state used for one yes/no; nothing downstream needs its history. |
| The finding's sentence does not name the user | "on noah's watchlist" | Reports hide usernames by default; the count is enough. |
| After keep rules, before favourites and the watching rules | Lower down | It is an explicit "do not remove this", closer to a keep rule than to activity. Doubt still comes first. |

Tests: fetch, name matching, series versus season scope, failed request, precedence, CLI.
312 tests.
