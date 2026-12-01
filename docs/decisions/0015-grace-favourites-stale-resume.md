# 0015: Grace period, favourites by season, stale resume positions

Date: 2026-11-04. Status: accepted (owner: "Rule changes first", after the what-if in 0013).

## What changed

Three rule changes, for movies and seasons alike where they apply:

1. **A grace period for additions nobody has watched.** New policy key
   `unwatched_grace_months` (3). "Recently added" now protects an item only for this long
   after its add date, instead of for the whole inactivity window. Anything that *was*
   watched is judged by the activity rules as before, so the only items that change
   category are additions nobody opened within the grace period. Both rule sets, same key.
2. **A series favourite protects the seasons a fan has watched, is partway through, or
   would start next, not the whole run.** `SeasonUserStateFact.is_next_for_user` (computed
   in `season_facts`: the lowest season after the highest one the user watched at the
   engagement threshold; the first season if none). Seasons a fan has not reached carry the
   `favorited` flag and are judged normally. Movies are one item, so their favourite rule is
   unchanged.
3. **A resume position protects only while its last play is inside the window.** An
   undated resume still protects (safe reading). Otherwise the item carries `stale_resume`
   and falls through. An *engaged user partway through a season* still protects it whatever
   the date: that is the owner's "someone slowly working through a show keeps the season
   they are on" (0009), and it is a different signal from a parked resume bar.

Tests: 290 (8 new or rewritten).

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| One grace key for movies and seasons, 3 months | Per-tier grace keys | The question "did anyone open it after it arrived" has the same answer window whatever the tier; the tiers are about how long *watched* things stay. One number to tune. |
| The grace period is shorter than every window (3 < 4 < 9) | Equal to the window | That is the whole point: 5.3 TiB sat under "recently added" for things nobody had opened (0013's what-if). |
| A fan's "next" season is computed from engagement, not from any play | From any play | A fan who sampled S3's pilot after finishing S1 is up to S2, not S4. Sampling never counts (0012). |
| The next season counts even when the fan has watched nothing | Only watched seasons | A fan who favourited a show and has not started it keeps its first season; that is what the favourite means for a new viewer. |
| Partway-through stays unconditional; only the resume bar ages | Ageing both | The owner's ruling about slow viewers is about episodes played, which is evidence of intent; a resume position with no play in four months is a bar nobody came back to. |

## Effect on the real server (scan #7, after the change)

| | Before (0013) | After |
|---|---|---|
| Movie candidates | 3,264 GiB (319 + 138) | **3,837 GiB** (348 never played + 178 review cleanup) |
| Season candidates | 2,241 GiB (149 + 32) | **3,819 GiB** (219 + 34) |
| Seasons protected by "recently added" | 166 | 65 |
| Seasons protected by favourite | 130 | 47 (83 more carry `favorited` and were judged normally) |
| `stale_resume` flags (seasons) | - | 40 |

About 7.5 TiB of candidates in all, up from 5.5. Pending marks from a read-only dry run:
208 movies would gain the `deletion` tag in Radarr; 65 more seasons would be unmonitored
and 46 more series tagged in Sonarr. Neither has been applied; both need the owner's
confirmation at the prompt.
