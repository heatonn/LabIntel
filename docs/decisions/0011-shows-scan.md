# 0011: Jellyfin shows scan and Sonarr matching (V0.2 M2)

Date: 2026-11-03. Status: accepted.

## What changed

- `policy.libraries` may name `tvshows` libraries; `select_libraries` accepts them and
  `movie_libraries` / `show_libraries` split the selection. `policy.yaml` now lists
  *Movies*, *Ornelas' Oddities*, *Shows*, *Anime*.
- Jellyfin models gained the fields series, seasons and episodes carry (`type`,
  `index_number`, `parent_index_number`, `series_id`, `season_id`, `premiere_date`,
  `child_count`; `played_percentage` / `unplayed_item_count` on folder user data). The
  client gained a generic `iter_items(user, library, type, fields=)` and `items_by_id`;
  `iter_movies` / `movies_by_id` are thin wrappers.
- `src/jft/shows.py`: `fetch_shows` with the same coverage rules as the movie scan. Per TV
  library: the first successful user (admins first) fetches Series (with path, provider ids,
  date created), Seasons, and Episodes (with premiere and created dates); every other user
  fetches Series and Episodes without fields, in pages of 1000, for watch state only;
  titles a later user can see that the details user could not are backfilled by id.
- Tables `series`, `series_libraries`, `seasons`, `episodes`, `user_series_states`
  (favorite, played percentage), `user_episode_states` (played, count, resume, last played),
  `shows_runs`; `sonarr_series.series_id` + `matched_by`. Migration `0005`.
- `Store.save_shows`: upsert by Jellyfin id; library links and missing marking under the
  movie rules (observed libraries, complete scans only); episode states written with a
  SQLite `INSERT ... ON CONFLICT DO UPDATE` in chunks of 3,000 rows (`EPISODE_STATE_CHUNK`);
  failed users keep their rows; then Sonarr series matched by TVDB id, IMDb id, then folder
  name.
- `jft scan` runs the shows scan when the policy names a TV library and reports
  `Shows: N new series, ... episode states written`.
- Policy keys for the rules to come: `season_min_episodes_played` (3; owner's rule that
  fewer played episodes is sampling, not viewing), `first_season_inactivity_months` (12),
  `last_season_recent_air_months` (6), `large_season_gib` (50), the Sonarr tag names.
- 15 new tests (225).

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| Episode watch state per user, not only season aggregates | Jellyfin's season `PlayedPercentage` | The 3-episode threshold, "which episode was last played", and resume positions need per-episode rows; aggregates cannot express them. |
| No media sources for episodes | Fetching sizes from Jellyfin | Sonarr already has per-season sizes and import dates; fetching 12,000 media source lists would multiply the heaviest request for nothing the rules need. |
| Seasons fetched once (details pass only) | Per user | A season's identity does not vary by user; its per-user aggregates are derivable from episode states. |
| Core bulk upsert for episode states | The ORM select-then-update used for movie states | ~800,000 rows per scan (12,000 episodes x 66 users); loading them as ORM objects each scan would take minutes and gigabytes. The movie path stays as it is (55,000 rows). |
| Series matched to Sonarr by TVDB, then IMDb, then folder name | Title matching | TVDB is Sonarr's key; folder name catches misidentifications the way file name did for movies. |
| Absent episodes marked missing when their series is present or was just marked missing | Only when the series is present | A removed series takes its episodes with it; the first version missed that and a test caught it. |
| Bulk upsert chunks of 3,000 rows | 5,000 | The first real scan crashed with `sqlite3.OperationalError`: SQLite accepts at most 32,766 bound parameters per statement, and 5,000 rows x 9 columns is 45,000. 3,000 x 9 = 27,000 leaves room if a column is added. A test now saves 6,000 states. |
| `shows_runs` separate from `scan_runs` | Columns on `scan_runs` | Same reason as `radarr_runs`: no change to an existing table's shape. |
| The 3-episode threshold is a policy key now, applied in M3 | Hard-coding it in the rules later | The owner set the number; the rules will read it. |

## Not done yet

Season rules (M3) and the report (M4). The first real scan (4 Nov 2026, scan #7) ran in
15 minutes and matched all 258 Jellyfin series to Sonarr; findings in `docs/setup-notes.md`.
