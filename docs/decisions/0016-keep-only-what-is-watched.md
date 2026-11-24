# 0016: Seasons are kept only while someone is actively watching

Date: 2026-11-24. Status: accepted. Ruling from the owner after asking the server's users.

## The ruling

"We only want to keep a show season if someone is actively watching it. Otherwise delete
the entire show including season 1 at the same time. If someone is watching a season,
however, don't delete the future seasons."

## What changed

The season rules (`season_rules.py`) now judge the **show as a unit**, with the watchers'
position deciding which seasons stay:

| Situation | Seasons before the earliest watcher | The watched season and later | Specials |
|---|---|---|---|
| Nobody actively watching any season | candidate | candidate | candidate |
| Someone actively watching season N | candidate (`behind_watchers`) | protected (`watching` / `show_watched`) | protected |

Whole-show holds come before that: a season keep rule or the series' `keep` tag in Sonarr;
the grace period, now measured from the show's **newest** download (so a requested season
nobody has opened gets its chance and a show never goes in pieces); and popularity, now
**off by default** (`series_popular_min_votes: null`).

Gone for seasons: the first-season tier (`first_season_inactivity_months`), the ongoing
rule (`last_season_recent_air_months`), the favourite protection, the partway-through
protection at any date, and recent activity as a per-season rule. Tiers stay on the finding
for the report only. The movie rules are untouched.

**"Actively watching"** is computed in `season_facts.py` per user and season
(`SeasonUserStateFact.is_active`): the user's latest play in the season is inside
`inactivity_months` and they played at least `active_min_episodes_played` of its episodes
(new key, default 1), or they have a resume position in it (dated inside the window, or
undated). **"Watched"** (history, deciding never-played versus review-cleanup) still needs
`season_min_episodes_played` (3); fewer is sampling.

New facts: `series_active_seasons`, `series_latest_added`. New finding field:
`users_active`; new reasons: `watching`, `show_watched`, `show_inactive`, `behind_watchers`.
`season_report.scrub_users` now scrubs every "by <name>" the rules write. 281 tests.

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| One episode inside the window makes a user active (`active_min_episodes_played: 1`) | The three-episode threshold | Under the old rules sampling cost nothing; now it decides whether a whole show goes. Someone who started a show last week should not lose it. The knob exists; raising it to 3 makes active watching and watched history the same test. |
| The frontier is the lowest season anyone is active in; everything before it is a candidate | Keeping everything someone has ever reached | The ruling: a season is kept only if someone is actively watching it or it is a future season for them. Seasons the watchers are past are done with. |
| Specials follow the show | Always protected (0012) | "Delete the entire show" includes them; when someone is watching, they are kept with the rest. |
| Grace period measured from the show's newest download | From each season's own import | A new season on an old, unwatched show would otherwise be a candidate the day it arrived, and the old seasons would go first: a show deleted in pieces, which the ruling forbids. |
| Popularity off by default for shows, knob kept | Removing the rule | The ruling says only watching keeps a season. The lever stays for a change of mind; the first estimate shows what it costs (below). |
| Favourites become a flag | Keeping 0015's fan logic | A favourite is not watching. The flag keeps it visible in the report. |
| Engaged-partway-at-any-date protection dropped | 0009's "slow viewer keeps their season" | The users chose "actively"; a viewer who last played in May is not watching in November. The window is the knob. |

## Estimate on the real server (scan 9 of 20 November, evidence age relaxed for the estimate)

| | Before (0015) | After (0016) |
|---|---|---|
| Season candidates | 3,819 GiB (253 seasons) | **5,543 GiB (281 seasons)** |
| Protected | 419 | 402 (149 `watching`, 127 `show_watched`, 103 grace, 23 keep tag) |

261 shows: 138 would go entirely, 75 have someone watching, 8 are trimmed behind the
watcher (Better Call Saul keeps S5 and S6, The Bear keeps S2 to S5, Daredevil keeps S3).
Shows that go entirely include The Boys (1.0M votes, 178 GiB), Dexter (963k, 359 GiB),
House of the Dragon, True Detective, Arcane, Death Note and Fullmetal Alchemist:
Brotherhood. Supernatural is listed too but carries the `transcoded` tag, so marking leaves
it alone. If any of these should stay, the levers are the series `keep` tag in Sonarr,
`jft keep "<show>" --season N`, or `series_popular_min_votes`.

## Not done

Nothing has been marked under the new rules. `jft mark --kind seasons` needs a scan younger
than 48 hours; the next run will also re-monitor seasons the new rules protect and
unmonitor the new candidates, in one confirmed batch.
