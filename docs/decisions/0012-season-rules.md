# 0012: Season rules (V0.2 M3)

Date: 2026-11-04. Status: accepted; thresholds open to tuning after the first findings.

## What changed

- `src/jft/season_facts.py`: `load_season_facts(store, policy, now)` builds one `SeasonFacts`
  per (series, season number) from both sides of the database. The Jellyfin side gives the
  season item, its present episodes, the latest premiere date, and the per-user episode
  states folded into one `SeasonUserStateFact` per user (episodes played, episodes with a
  resume position, latest play, undated plays, series favourite). The Sonarr side, joined
  through the M2 match, gives files, size on disk, airing dates, import dates, monitoring,
  tags and votes. The evidence context comes from the latest `shows_runs` row, not the movie
  scan, so staleness and coverage are the TV scan's own.
- `src/jft/season_rules.py`: `evaluate_season` (pure). Order: doubt, specials, keep rule /
  Sonarr `keep` tag, favourite, in progress, ongoing, popular, recently added, recent
  activity, never played (or only sampled), review cleanup. `Tier` (specials / first / inner
  / last) picks the window. Flags: `large`, `unmanaged`, `id_mismatch`, `unmonitored`,
  `transcoded`, `needtranscode`, `deletion_tagged`, `episode_count_mismatch`, `sampled`,
  `users_excluded`.
- `src/jft/season_report.py` and `jft report --kind seasons`: text summary with a tier line
  and a "transcode candidates" list (protected seasons over `large_season_gib`), CSV and JSON
  with a `kind` column, `--show`, `--sort size`, `--include-users` as for movies.
- Policy: `series_popular_min_votes` (200,000) added; `season_min_episodes_played`,
  `first_season_inactivity_months`, `last_season_recent_air_months`, `large_season_gib` now
  read by the rules.
- `Store.save_sonarr` now matches Sonarr series to Jellyfin series too (M2 only matched in
  `save_shows`, so a fresh database's first scan linked nothing until the second scan). The
  scan line reports `N matched to Jellyfin`.
- `facts.scope_users` shared by both fact loaders. 46 new tests (272).

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| The engagement threshold applies to activity and "never played", and an engaged user partway through makes the season *in progress* | Any play counting | Owner's rule (3 Nov 2026): fewer than three played episodes is sampling. A user at three or more who has not finished is still watching; one at one or two is not protecting anything. |
| Latest activity is taken over engaged users only | Over everyone | Otherwise a sampler's recent pilot view would protect the season through the activity rule after failing the threshold everywhere else. Sampling is still visible: the `sampled` flag and `users_sampled` column. |
| Series popularity has its own key, `series_popular_min_votes` | Reusing `popular_min_votes` (6,500) | Sonarr's counts are IMDb-scale: median 28k on this server, 75th percentile 130k, Breaking Bad 2.7M. First set at 200k (top fifth). **Owner's ruling (4 Nov 2026): only the top 10% of shows are kept for popularity**, so `policy.yaml` says 370,000: the cut between Succession (371,994) and One Piece (371,738), 28 of 267 series. The code default stays 200k for other servers. |
| A last season with no airing dates on a continuing show is *ongoing* | Not protected | Safe direction. Two real cases (Marvel Zombies S01, Bleach S17). An ended show with no dates is judged normally (How It's Made S32). |
| Jellyfin/Sonarr episode-count disagreement is a flag, not a doubt | Insufficient data (as 0009 drafted) | Real data: the disagreements are double-episode files (SpongeBob 41 Sonarr episodes in 30 files). Nothing is wrong with the season. |
| `transcoded` means the season (or whole series) is unmonitored *and* the series carries a `transcoded*` tag | Any unmonitored season on a tagged series | Matches the owner's convention exactly; a tagged series can still have monitored seasons that have not been transcoded (One Piece S23). |
| Sonarr-only seasons (files on disk, no Jellyfin season) are facts with the doubt `not_in_jellyfin` | Ignored | Files Jellyfin has not indexed are a library problem to surface, not to judge. None on the real server today. |
| First season = the lowest non-special season number Sonarr lists for the series | Season 1 literally | Same thing on this server (every series starts at 1) but robust to shows whose early seasons were never added. |
| Played episodes with no date are a doubt (`playback_without_date`), as for movies | Counting them as old activity | 28 real seasons. "Mark season played" in Jellyfin sets the flag without a date; the toolkit cannot tell when. The owner can decide later whether these should count as engagement without recency. |

## First findings on the real server (scan #7, 4 Nov 2026)

702 seasons: 554 protected (10.9 TiB), 107 never played (1.09 TiB), 11 review cleanup
(184 GiB), 30 insufficient data. Tiers: 248 first, 345 inner, 105 last, 4 specials. Why
protected: recently added 159, in progress 150, favourite 130, popular 59, Sonarr `keep` 22,
ongoing 20, recent activity 10. Flags: sampled 184, unmonitored 98, transcoded 91,
deletion-tagged 48, large 29. 26 protected seasons over 50 GiB are transcode candidates
(Gurren Lagann S01 174 GiB, Moriarty the Patriot S01 170 GiB, Black Clover S01 116 GiB, One
Piece S13/S19/S22 under the `keep` tag). One Piece carries `keep` and `transcoded` in Sonarr
as of this scan, so its unmonitored seasons are transcoded, not the owner's deletion
candidates as the scan #5 notes assumed.

## Not done yet

M4: season rows merged into the main report, `jft keep` for a season (the `exclusions` field
exists on the facts and is honoured by the rules, but nothing writes it yet), marking in
Sonarr. The V0.2 milestone write-up and PDF.
