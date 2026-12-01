# 0003: Radarr connector (Milestone 2b)

Date: 2026-11-03. Status: accepted.

## Why

Jellyfin's `DateCreated` is derived from file modification times and is wrong for some
titles (a 2024 film dated 2011; see `docs/setup-notes.md`). The "recently added" protection
in Milestone 3 needs a date it can trust. Radarr records when it started tracking a movie
(`added`) and when the current file was imported (`movieFile.dateAdded`); the second is the
real answer. The owner runs two instances, HD and 4K, which also settles which file is the
4K copy without guessing from resolution.

## What changed

- `src/jft/http.py`: the GET-only client builder, shared by every connector. The read-only
  guard is now written once.
- `src/jft/radarr/`: models, client (`X-Api-Key` header, `/api/v3/system/status`,
  `/api/v3/movie`), and `fetch_radarr` over any number of instances.
- `RadarrSettings` in `config.py`: `RADARR_HD_URL/_API_KEY` and `RADARR_4K_URL/_API_KEY`.
  Either pair may be absent; a URL without a key is an error.
- Tables `radarr_movies` (one row per instance per movie, linked to `movies` when matched)
  and `radarr_runs` (per scan, per instance: ok/failed, counts).
- `jft scan` fetches Radarr after Jellyfin and saves it; `--skip-radarr` to opt out;
  `jft check` reports each instance. Dry run fetches but saves nothing.
- 21 new tests (102 total).

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| Match Radarr to Jellyfin by TMDB id, then IMDB id | Matching on title and year | Both sides carry provider IDs; titles differ in punctuation and year can be off by one. TMDB first because Radarr is keyed on it. |
| Match against every movie in the database, not only this scan's | Matching within the snapshot | A title Jellyfin failed to report this time still links, so a partial Jellyfin scan does not unlink Radarr rows. |
| One row per (instance, radarr_id); the 4K copy is its own row | Merging HD and 4K into one record | They are different files with different import dates and sizes, which is exactly what the 4K half-window rule needs. |
| New tables only; no change to existing tables | Adding Radarr columns to `scan_runs` or `movies` | `create_all` cannot alter an existing table and there are no migrations yet. The owner's `jft.db` already holds a real scan; it must keep working. Alembic is now overdue and Milestone 3 starts with it. |
| A failed instance leaves its rows untouched; an instance that answered marks absent movies missing | Treating any absence as missing | Same evidence rule as the Jellyfin scan: a gap is not a deletion. |
| Radarr failure does not fail the scan | Aborting | Jellyfin data is still worth saving; the Radarr run row records the failure and the summary line says `(INCOMPLETE)`. |
| Not paged | Paging `/api/v3/movie` | Radarr's movie endpoint returns the whole list; about a thousand rows is a few hundred KB. |
| Radarr's own `added` kept alongside `file_added_at` | Storing only the file date | A movie without a file (monitored, not yet downloaded) has no file date; `added` is the best available. |

## Rule for Milestone 3

"Date added" for a movie = the earliest `file_added_at` across its Radarr rows if any; else
the toolkit's `first_seen_at`; Jellyfin's `DateCreated` only as a cross-check and never when
it is earlier than the Radarr date. A Jellyfin movie with no Radarr row at all is flagged
`unmanaged` on the report (it may have been added by hand).
