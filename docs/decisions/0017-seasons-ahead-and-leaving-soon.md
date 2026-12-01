# 0017: One season ahead of each watcher, and the Leaving Soon collection in Jellyfin

Date: 2026-11-25. Status: accepted (owner, 24 Nov 2026).

## The requests

"Make it only leave 2 seasons up after the current watch season. I have it auto-request the
next season when someone's about to finish it. Like if it's a 5-season show and someone is
on season 2 then only keep seasons 2 and 3. Also if they could be added to the 'Leaving
Soon' collection that would be nice for organizing."

## Seasons kept ahead

New policy key `seasons_kept_ahead` (1, from the owner's example: on S2 keep S2 and S3).
Each actively watching user keeps the season they are on plus that many after it; the
union over all watchers is what stays. Everything else goes:

| Season, relative to the watchers | Reason | Category |
|---|---|---|
| before the earliest watcher | `behind_watchers` | by history |
| being watched | `watching` | protected |
| within `seasons_kept_ahead` after a watcher | `show_watched` | protected |
| further ahead than any watcher needs | `beyond_watchers` ("Jellyseerr re-requests it when they get there") | by history |

With two watchers on S1 and S5 of a six-season show, S1, S2, S5 and S6 stay and S3 and S4
go: each watcher keeps their own next season, and the gap between them is nobody's.
Specials still follow the show.

## The Leaving Soon collection: the first Jellyfin write

Decisions 0001 to 0016 held Jellyfin GET-only, forever. The owner asked for a collection
the users can browse, and a collection is the right tool for that: it is metadata, visible
in every client, and touches no file. So the rule is now **GET-only except collection
membership of one named collection**, with the same shape as the Radarr and Sonarr writes:

- `JellyfinClient(..., writable_collection="Leaving Soon")` admits exactly three requests:
  `POST /Collections` with that `name`, and `POST` or `DELETE /Collections/{id}/Items` for
  an id the client itself found or created under that name. Every other write, including
  `DELETE /Items/{id}` (which deletes media) and a `/Collections/{id}/Items` call for any
  other collection, is refused before it leaves the machine. A request with a body is
  refused outright: the allowed writes carry their arguments in the query string only.
- `jft collection` mirrors the **findings**: every movie and every season whose category is
  never_played or review_cleanup is in the collection and nothing else is. One confirmation
  per run (`--yes` skips the prompt, `--dry-run` changes nothing); journalled in
  `jellyfin_collection_actions` (migration 0007); `jft collection --log` shows the journal.
- Policy key `jellyfin_leaving_soon_collection: Leaving Soon`; `null` disables the command.

| Decision | Instead of | Why |
|---|---|---|
| The collection mirrors the findings, not the marks | Only what `jft mark` has applied | After a mark run they coincide; between runs the findings are the truer "leaving soon", and the collection needs no second source of truth. |
| Seasons on `transcoded*` / `needtranscode` series stay out of the collection | Every candidate season | Marking leaves those series alone (0014), so they are not leaving; the first dry run would have listed all 15 seasons of Supernatural. |
| A wholly leaving show goes in as its series item; a partly leaving one as its leaving seasons (owner, 25 Nov 2026) | Always seasons | Seasons alone did not surface as shows in the collection view; the owner wanted a show that is entirely leaving to appear as the show. "Wholly" counts judged seasons only, so a doubted season (no files) does not keep a show split into seasons. |
| The guard checks the collection id against ones the client resolved, not a name pattern | Trusting any id | The id is the only thing the request carries; binding it to a name lookup this client made is what stops a wrong id ever being written to. |
| Membership only, never create-and-delete the collection | Deleting and recreating each run | Deleting a collection is `DELETE /Items/{id}`, the very call that deletes media. It stays refused. |

Tests: allowlist near-misses, find/create/add/remove against the fake, plan and apply with
the journal, the CLI with its prompt. 290 tests.

## The collection is a warning, a month ahead (owner, 25 Nov 2026)

"Move the Leaving Soon criteria to a month before it leaves, gives people a month to watch
stuff." So the collection no longer mirrors today's candidates; it shows what the marks
will find `leaving_soon_warning_months` (1) from now. `warning_policy` shortens every
window by that much (`inactivity_months` 4 to 3, `uhd_inactivity_months` 3 to 2,
`unwatched_grace_months` 2 to 1, never below one month) and `jft collection` evaluates both
rule sets with that policy, facts included, since a season's "actively watching" depends on
the window. The marks keep the real windows. Set the key to 0 to get the mirror back.

| Decision | Instead of | Why |
|---|---|---|
| Shorten the windows, re-run the rules | A separate "expires in" date per item | Every rule that has a date in it moves together, including the frontier logic for shows, and nothing is special-cased. A title in the collection is exactly one the rules would mark a month from now. |
| Windows clamp at one month | Allowing zero | A zero window would make everything not played *today* a candidate; one month is the smallest band that still means "about to". |

## Learned on the real server (25 Nov 2026)

`GET /Items?includeItemTypes=BoxSet&searchTerm=` did not return the collection, so
`find_collection` now pages through every collection and matches the name itself. A
collection's members are listed only for a user: `collection_items` takes a user id and the
CLI uses the first administrator. `POST /Collections` with an existing name returns the
existing collection and replaces its contents, so the two "create" rows in the journal are
the same collection.

## Not done

Nothing has been applied under 0016 or 0017 yet; the dry run of 24 November showed 99
unmonitors, 39 re-monitors, 47 tags on and 20 off. The collection has never been created.
