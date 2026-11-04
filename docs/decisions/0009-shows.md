# 0009: V0.2 Shows, per-season cleanup

Date: 2026-11-03. Status: **proposed**; milestones below are the plan for V0.2.

## The requirement (owner, 3 Nov 2026)

Extend the toolkit from movies to TV: the *Shows* and *Anime* libraries, managed by one
Sonarr instance. Findings per **season**, not per series, so a viewer slowly working through
a show keeps the season they are on while other seasons are judged on their own. **First
seasons are kept longer**; later seasons may be removed and re-requested later. Shows come
before the Compression Lab and the web UI.

## Why per season

Sonarr's unit of files is the season (season folders, per-season monitoring, "delete
season files"), Jellyseerr requests are per season, and people stop watching between
seasons. A series-level verdict would delete the season someone is halfway through along
with the ones nobody opened; an episode-level verdict would produce thousands of findings
nobody can review. The season is the unit the owner acts on and the unit the data supports.

## Rules, as a first draft (to be refined with real data, like the movie rules were)

Evaluated per (series, season). Same shape as the movie rules: doubt, then protections,
then activity, first hit wins, flags ride along.

1. **Insufficient data**: as for movies (stale scan, failed user, missing from server), plus
   a season with no episode files on disk (nothing to clean) and a season Sonarr and
   Jellyfin disagree about (episode counts far apart).
2. **Keep / snooze**: toolkit exclusion on the series or the season; a `keep` tag on the
   series in Sonarr protects every season.
3. **Favorite**: any in-scope user favorited the series.
4. **In progress**: any in-scope user has a resume position in the season, or has played
   some but not all of its episodes (`PlayedPercentage` strictly between 0 and 100).
5. **Ongoing**: the season has an episode that aired within the window, or is still airing.
   A show people are keeping up with is not a cleanup candidate.
6. **Recently added**: the season's earliest file import (Sonarr) on or after the cutoff.
7. **Recent activity**: latest play of any episode in the season on or after the cutoff.
8. **Popular**: series-level TVDB/IMDb votes above a policy threshold (from Sonarr's
   `ratings`), same idea as movies.
9. **Never played**: no in-scope user has played any episode of the season.
10. **Review cleanup**: otherwise.

**First-season rule.** Season 1 (and specials are never candidates) uses
`first_season_inactivity_months` (proposed default 12) instead of `inactivity_months` (6).
The reason is the owner's: a first season is what someone tries; later seasons are what
someone re-requests once they are hooked. The window is a policy key so it can be tuned.

**Anime.** Same rules; anime libraries often have one long "season 1", which the first-season
rule then keeps longer by design. Absolute-numbered shows are a known Sonarr wrinkle; the
connector records Sonarr's season numbers and does not try to be clever.

**Size.** A season's size is the sum of its episode files, as Sonarr reports them; the same
"logical bytes, reclaim unknown" caveat applies.

## Marking seasons in Sonarr: the open design question

Sonarr tags are **per series**, not per season, so the movie approach (one `deletion` tag on
the thing to delete) does not transfer directly. Options, to decide before V0.2 M4:

| Option | How it looks in Sonarr | Trade-off |
|---|---|---|
| Per-season tag labels on the series: `deletion-s02`, `deletion-s03` | Filterable by tag; several tags on a series | Tags accumulate; label format must be parsed back; still reversible and visible |
| Unmonitor the season in Sonarr | Native per-season flag; Sonarr stops upgrading it | Overloads "monitored" with a meaning it does not have; the owner may unmonitor for other reasons |
| Toolkit-side list only; owner deletes season files in Sonarr by hand | No Sonarr write at all | Loses the "see it where you act" property that made the movie tag useful |

Proposed: per-season tag labels (`deletion-s02`), created on demand like the movie tag, with
the same reconciliation, journal and allowlist. Re-requesting a deleted season later goes
through Jellyseerr or Sonarr's own search as today; the toolkit does not need to be involved.

## Milestones

- **V0.2 M1, Sonarr connector.** GET-only client (`X-Api-Key`), models for series (with
  `ratings`, `tags`, `seasons[]` statistics), episodes (`/api/v3/episode?seriesId=`) and
  episode files (`/api/v3/episodefile?seriesId=`, size and `dateAdded`). Fake server, tests.
  Tables `sonarr_series`, `sonarr_seasons`, `sonarr_episode_files`.
- **V0.2 M2, Jellyfin shows scan.** Libraries of type `tvshows` selected by `policy.libraries`;
  Series, Season and Episode items; per-user episode watch state with the same details-once /
  light-request pattern (about 12,000 episodes × 66 users, in pages of 1000). Match series to
  Sonarr by TVDB id, then IMDb, then folder name. Tables `series`, `seasons`, `episodes`,
  `user_episode_states` (unique episode+user), links to libraries.
- **V0.2 M3, season rules.** `season_facts.py` and `season_rules.py` (pure), the regression
  list from the rules above, policy keys `first_season_inactivity_months`,
  `series_popular_min_votes`.
- **V0.2 M4, report and marking.** Season rows in `jft report` (CSV/JSON with a `kind`
  column), `jft keep` for series or season, `jft mark --tag deletion` extended to seasons
  with the chosen Sonarr representation, journalled.
- **Docs**: a milestone write-up and PDF per milestone; the learning guide and the
  changes-by-module document extended.

## Not in V0.2

The web UI (V0.4), the Compression Lab (V0.3), music, live TV, collections.
