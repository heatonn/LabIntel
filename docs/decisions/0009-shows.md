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
   some but not all of its episodes, **having played at least `season_min_episodes_played`
   (3) of them** (or every episode of a shorter season). Fewer than that is sampling: a
   viewer who watched the pilot and stopped does not protect the season (owner, 3 Nov 2026).
   The same threshold applies to *recent activity* (rule 7) and *never played* (rule 9): a
   season counts as played by a user only at three or more episodes.
5. **Ongoing**: the season is the show's last and has an episode that aired within
   `last_season_recent_air_months`, or has episodes still to air. A show people are keeping
   up with is not a cleanup candidate.
6. **Recently added**: the season's earliest file import (Sonarr) on or after the cutoff.
7. **Recent activity**: latest play of any episode in the season on or after the cutoff.
8. **Popular**: series-level TVDB/IMDb votes above a policy threshold (from Sonarr's
   `ratings`), same idea as movies.
9. **Never played**: no in-scope user has played any episode of the season.
10. **Review cleanup**: otherwise.

**Three tiers of season (owner, 3 Nov 2026).** The goal is to remove as much as possible
while the show stays watchable for a new viewer and for a current one:

| Season | Window | Why |
|---|---|---|
| Inner seasons | `inactivity_months` (6) | Easiest to remove; anyone who wants them re-requests |
| First season | `first_season_inactivity_months` (proposed 12) | What a new viewer tries first; keep it available longer |
| Last season, while its latest episode aired within `last_season_recent_air_months` (6) or the show is still airing | protected by the **ongoing** rule | What current viewers are watching or waiting on |

A last season whose final episode aired more than six months ago is an inner season for
cleanup purposes. Specials (season 0) are never candidates. All three numbers are policy
keys.

**Anime.** Same rules; anime libraries often have one long "season 1", which the first-season
rule then keeps longer by design. Absolute-numbered shows are a known Sonarr wrinkle; the
connector records Sonarr's season numbers and does not try to be clever.

**Size.** A season's size is the sum of its episode files, as Sonarr reports them; the same
"logical bytes, reclaim unknown" caveat applies.

## Marking seasons in Sonarr (owner's choice, 3 Nov 2026)

Sonarr tags are **per series**, not per season. The owner chose: **unmonitor the candidate
seasons** in Sonarr, and put one series-level tag (`deletion`, the label already in use) on
any series that has at least one marked season. Unmonitoring is Sonarr's own per-season flag, so a marked season
is visible in the series view, Sonarr stops upgrading it, and a later Jellyseerr request
re-monitors and re-grabs it: exactly the "remove now, re-request later" workflow. The tag
makes the affected series filterable in one list.

Consequences for the write allowlist: unmonitoring a season is `PUT /api/v3/series/{id}` with
the full series object, so the Sonarr client must keep the object as last fetched and the
guard must verify that the body differs from it *only* in `seasons[].monitored` (and `tags`
for the series tag). Reconciliation is the same shape as movies: the set of seasons that
should be unmonitored-for-deletion versus the set that is, journalled per season. A season
the owner re-monitors by hand is unmonitored again on the next run if it still qualifies; a
season to keep gets a keep rule or the series gets the `keep` tag. Seasons that were already
unmonitored for the owner's own reasons before the toolkit touched them are recorded as such
in the journal and never re-monitored by the toolkit.

**The owner's existing Sonarr convention, which the toolkit adopts (3 Nov 2026).** The
first Sonarr scan showed the vocabulary already in use on series: `deletion` (14 series),
`transcoded` (4), `transcodedgoodqual` (1), `needtranscode` (1), `keep` (2), `dub` (2), plus
Jellyseerr's requester tags (`1-noah`, ...). Unmonitoring is how the owner stops Sonarr
re-downloading a season that was transcoded by hand. So:

- **Unmonitoring is the shared mechanism for every disposition.** A season marked for
  deletion *and* a season marked for transcoding are both unmonitored; the series tag says
  which: `deletion`, `needtranscode` (awaiting), `transcoded` (done; `transcodedgoodqual`
  counts as done). The toolkit uses these labels, not invented ones; they are policy keys
  (`sonarr_deletion_tag: deletion`, `sonarr_need_transcode_tag: needtranscode`,
  `sonarr_transcoded_tags: [transcoded, transcodedgoodqual]`, `sonarr_keep_tag: keep`).
- **Pre-existing unmonitored seasons are classified by their series tags (owner's
  correction, 3 Nov 2026).** Of the 98 seasons with files already unmonitored, the 27 on
  series tagged `transcoded*` **are transcoded** and stay exactly as they are, forever
  unmonitored. The 71 on series with no `transcoded*` tag (One Piece S01–S22, The Rookie S08,
  ...) are **deletion candidates the owner marked by hand** by unmonitoring them. The
  toolkit treats them as deletion-marked: the first `jft mark` run tags their series
  `deletion` so Sonarr and the toolkit agree (one approval), they are journalled as
  pre-existing, and they follow the deletion rules from then on.
- **Series-level unmonitoring** with a `transcoded*` tag (Supernatural, It's Always Sunny,
  Top Gear) is transcoded too: left alone.
- **Re-monitoring applies only to deletion-marked seasons, including the owner's 71.** If any
  in-scope user starts watching a deletion-marked season, the next run re-monitors it. A
  `transcoded*` or `needtranscode` season is never re-monitored by the toolkit, because
  Sonarr would re-download the original.
- The `transcoded` tag is set by whatever did the transcoding: the owner today, the
  Compression Lab's full-film path (V0.3+) later. V0.2 never sets `transcoded`, only
  `deletion` and, for large protected seasons, `needtranscode` (with approval).

**Reconciliation is two-way (owner, 3 Nov 2026).** If a season the toolkit unmonitored is
watched again (any in-scope user starts it, so the rules no longer make it a candidate), the
next `jft mark` run **re-monitors it** in Sonarr, journalled like the unmonitor was. This
covers the toolkit's own unmonitors and the owner's hand-marked deletion candidates alike;
transcoded seasons are never re-monitored (above). The `deletion` tag comes off a series
when no season of it is marked any more.

**Transcoding is the other disposition for shows, and sizes drive it (owner, 3 Nov 2026).**
Popular, very large shows (One Piece: several seasons over 100 GiB each, watched by many
accounts) should not be deleted but can be transcoded hard before quality suffers. So:

- Season rows in the report carry size, episode count and a watch count, and the report can
  be sorted by size so the biggest seasons are visible whatever their verdict.
- A season that is protected by activity or popularity but large is a **transcode
  candidate**, not a deletion candidate. In V0.2 the report flags it (`large`, threshold a
  policy key, proposed `large_season_gib: 50`); in V0.3 the Compression Lab turns that into
  measured sample encodes and the `transcode` disposition, applied per season.
- A season carries `deletion` or `transcode` but never both, as for movies (0005, 0006).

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
