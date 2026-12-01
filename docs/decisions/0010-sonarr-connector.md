# 0010: Sonarr connector (V0.2 M1)

Date: 2026-11-03. Status: accepted. First milestone of V0.2 Shows (decision 0009).

## What changed

- `SonarrSettings` (`SONARR_URL`, `SONARR_API_KEY`; one instance, both optional, one without
  the other is an error).
- `src/jft/sonarr/`: models (`Series` with per-season `statistics`, `EpisodeFile`, `Tag`,
  `SystemStatus`), a GET-only `SonarrClient`, and `fetch_sonarr` which reduces the series
  list plus one `episodefile?seriesId=` call per series-with-files to one record per season.
- Tables `sonarr_series`, `sonarr_seasons` (unique series+number), `sonarr_runs`; migration
  `0004`. `Store.save_sonarr` upserts by Sonarr ID, marks vanished series and seasons
  `missing_since`, and keeps a season's import dates when its file call failed.
- `jft check` reports Sonarr; `jft scan` fetches and saves it after Radarr; `--skip-sonarr`.
- 16 new tests (210).

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| One record per season, built from Sonarr's season statistics plus the episode files | One record per episode | The season is the unit the rules and the owner act on (0009); episode-level rows would be tens of thousands with no decision attached. The episode files are still read for the one fact statistics lack: when each season's files were imported. |
| `episodefile?seriesId=` only for series that have files | For every series | Halves the calls on a library with many monitored-but-empty shows. |
| A failed per-series file call marks that series' seasons `files_observed = False` and the store keeps their previous import dates | Aborting, or blanking the dates | Same evidence rule as everywhere else: a gap is not a fact. `SonarrSnapshot.complete` is false so the report can say so. |
| `last_season_number` stored on the series (highest non-special season Sonarr knows) | Computing it in the rules | The first/last season tiers (0009) need it, and specials must not count. |
| Specials are season 0 rows like any other | Dropping them | They are real files; the rules will simply never make them candidates. |
| Series votes and rating from Sonarr's `ratings` | A separate metadata source | Same reasoning as Radarr popularity (0006); the series-level popularity rule will use them. |
| No matching to Jellyfin yet | Matching now | Jellyfin's series scan is M2; matching by TVDB id, then IMDb, then folder name lands with it. |
| GET-only client with no allow function | Sharing Radarr's allowlist | V0.2 M4's writes are different (unmonitor a season = a full-series PUT) and get their own guard then. |

## For M2

Jellyfin series/season/episode scan with per-user episode state; match `sonarr_series` to
Jellyfin series by TVDB id, IMDb id, then folder name; `select_libraries` learns the
`tvshows` type.
