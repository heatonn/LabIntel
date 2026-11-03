# 0007: The report, review commands, Radarr tags and popularity (Milestone 4)

Date: 2026-11-03. Status: accepted. V0.1's last planned milestone.

## What changed

- **`jft report`** replaces `jft findings` (kept as a hidden alias). Text summary by
  default; `--format csv|json` exports every finding (or one `--show` category) to stdout
  or `--out FILE`; `--sort activity|size`; `--include-users` to put usernames back.
  The text summary ends with a "Fix in Jellyfin" list of `id_mismatch` titles.
- **`jft keep MOVIE [--reason]`, `jft snooze MOVIE (--days N | --until YYYY-MM-DD)`,
  `jft unkeep MOVIE`.** `MOVIE` is a Jellyfin item ID or an exact title; an ambiguous or
  unknown title lists the candidates with their IDs. Toolkit state only; nothing is sent
  to Jellyfin or Radarr.
- **Radarr tags are read** (`/api/v3/tag` for labels, the movie's tag ids) and stored per
  row. A `keep` tag (name from `policy.radarr_keep_tag`) protects like a keep rule, reason
  `radarr_keep_tag`, checked right after the toolkit's own exclusions.
- **Popularity is read** from Radarr (`popularity`, TMDB and IMDB votes and ratings) and
  stored. Rule **4b `popular`** protects when `tmdb_votes >= popular_min_votes` (5000) or
  `popularity >= popular_min_popularity` (50); either threshold may be `null`.
- Migration **0002** adds six nullable columns to `radarr_movies`. 25 new tests (173).
- `src/jft/report.py` holds all formatting; `cli.py` stays thin.

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| Usernames out by default, `--include-users` to add them | Names always present | Watch history is personal data (blueprint §10). The sentence says "by a user" unless asked; the count of users checked stays. |
| Explanation scrubbed by substitution, not rebuilt | Two explanation builders | One source of truth for the sentence (the rules); the report only redacts. A test checks the original finding is untouched. |
| Sort: never played first, then oldest activity, then largest | Largest first | The oldest-untouched titles are the clearest candidates; size is the tiebreak and an explicit `--sort size` alternative. |
| `MOVIE` accepts an ID or an exact title | ID only | Typing an ID from a report is error-prone; an exact title is unambiguous for almost every film and the command refuses when it is not, listing the IDs. |
| Snooze takes `--days` or `--until`, exactly one | Free-form durations | Two clear spellings, no parsing surprises; both expire at UTC midnight-aligned times the report shows. |
| Radarr `keep` tag is checked after the toolkit's exclusions | Before, or merged | Both protect; the report names whichever applied. The toolkit's own rule carries a reason text, so it is reported first when both exist. |
| Popularity thresholds as policy keys with a `null` off switch | Fixed numbers | Decision 0006: they will be wrong for this library on the first try; the export carries popularity and votes on every row so the owner can see the effect before changing them. |
| Highest popularity across a movie's Radarr rows | HD row only | The 4K instance may hold the fresher metadata; the signal is about the film, not the file. |
| Unknown tag ids are dropped silently | An error | Radarr can leave dangling ids after a tag is deleted; they carry no information. |
| New columns only, via migration | Rebuilding the database | The owner's `jft.db` keeps its history and upgrades in place; `test_pre_migration_database_is_stamped_then_upgraded` proves the path from a file that predates migrations. |

## What V0.1 now does end to end

`jft check` → `jft scan` → `jft report --format csv --out findings.csv` produces a
reviewable list from the real server with no write to Jellyfin or Radarr. `jft keep` and
the Radarr `keep` tag make a decision survive the next scan. Tagging for deletion is
V0.1.1 (decision 0005).

## Open

- The report does not yet show a per-file line for multi-version movies; it marks "4K copy
  is the reviewable part" on the listing. A per-file CSV is a V0.1.1 refinement alongside
  tagging, which is per Radarr row.
- Thresholds for `popular` are untested against the real list until the next scan brings
  popularity in.
