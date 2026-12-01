# 0020: A named user's watch history protects

Date: 2026-11-29. Status: accepted (owner).

## The request

"Keep everything certain users have watched in the past. Specifically I want to keep
everything I have watched on the server (to later recommend to others to watch), laid out
in the same way. Keep only completely watched. Also have another section for infinitely
keeping partially watched items for certain people."

## What changed

Two policy lists beside `protect_watchlist_users`, each of Jellyfin usernames (any case) or
user ids, each empty by default:

| Key | Keeps | Reason on the finding |
|---|---|---|
| `protect_watched_users` | what a named user watched **completely**: a movie Jellyfin marks played; a season in which they played every episode | `watched_keep` |
| `protect_partially_watched_users` | what a named user **started and did not finish**, with no time limit: a movie with a resume position; a season with at least `season_min_episodes_played` (3) episodes played, but not all | `partial_keep` |

Both rules sit right after the watchlist rule in both ladders (after doubt and the keep
rules, before everything else) and need no new data: the per-user states the scan already
stores carry it. `jft scan` prints whose history is kept and warns about a name that
matches no user. `policy.yaml` sets `protect_watched_users: [noah]`, as the owner asked;
the owner then put noah on the partial list as well.

| Decision | Instead of | Why |
|---|---|---|
| Two separate lists | One list with a mode | The owner asked for them as separate sections; different people can be on each. |
| "Completely" for a season is every Jellyfin episode played | The three-episode "watched" threshold (0012) | The owner said only completely watched. Nine of ten is the partial list's business. |
| The season is the unit, not the show | A finished season keeping the whole show | It matches every other season rule; a show finished to S2 keeps S1 and S2, and S3 is judged on its own. |
| Partial needs `season_min_episodes_played` episodes (revised the same day) | A single played episode, as first built | The first version kept Oshi no Ko, Food Wars and High School DxD on one episode each. The owner: "Make it 3 episodes to count as watching. If it's only 1 and I want to watch it I'll add it to the watchlist." |
| The two lists do not overlap | Partial also covering finished titles | A finished title is not partly watched; someone who wants both goes on both lists. |
| No username in the finding's sentence | Naming who watched it | Reports hide usernames by default (as for the watchlist rule). |

## Effect on the real server (scan 14)

With `protect_watched_users: [noah]`: 19 movies (193 GiB) and 35 seasons (725 GiB) carry
`watched_keep`, among them Oppenheimer, Sinners, Fullmetal Alchemist: Brotherhood S01,
Cowboy Bebop S01 and Frieren S01. Most were protected by another rule already; the list
rescues 2 movies and 21 seasons from candidacy (609 to 607 movies, 268 to 247 seasons).
With noah on the partial list too (the owner added him the same day) and the three-episode
threshold, 10 seasons carry `partial_keep`; 8 were protected anyway, and the list rescues
2 from candidacy: Dr. STONE S04 (12 of 37 episodes, 95 GiB) and One-Punch Man S03 (8 of 12,
17 GiB). Under the first, one-episode version it was 23 seasons and 6 rescued; Oshi no Ko
S01, Food Wars S01, High School DxD S02 and Agents of the Four Seasons S01 are candidates
again. No movies: noah has no unfinished movie.

Tests: both rules for movies and seasons, name matching, precedence. 317 tests.
