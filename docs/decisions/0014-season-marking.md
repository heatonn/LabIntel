# 0014: Marking seasons in Sonarr (V0.2 M4)

Date: 2026-11-04. Status: accepted. The first write to Sonarr; nothing is ever deleted.

## What changed

- `src/jft/sonarr/client.py`: `SonarrClient(..., writable_tags={...})` gains a write
  allowlist in the style of Radarr's (0005). Two requests pass: `POST /api/v3/tag` with a
  writable label, and `PUT /api/v3/series/{id}` whose body is the series **exactly as this
  client last fetched it** (`series_raw()` remembers every series) differing only in
  `seasons[].monitored` and in `tags`, where the tag ids that changed are all writable
  labels. `differs_only_in_monitoring_and_tags` is the checkable rule. Anything else is
  refused before it reaches the network. Without `writable_tags` the client is GET-only, as
  before.
- `src/jft/sonarr/marks.py`: `plan_seasons`, `plan_unmark_seasons`, `describe`,
  `apply_plan`. One PUT per series; every season and tag change journalled.
- Journal `sonarr_season_actions` (migration 0006): `unmonitor`, `monitor` (re-monitor),
  `tag_add`, `tag_remove`, and `preexisting` for seasons that were already unmonitored
  before the toolkit touched the series. `Store.season_journal_state()` reduces it to what
  still stands: seasons the toolkit unmonitored, series it tagged.
- `season_exclusions` (migration 0006): `jft keep / snooze / unkeep "<series>" --season N`.
  The season rules already honoured the facts' `exclusions`; now something writes them.
- `jft mark --kind seasons [--dry-run] [--yes] [--no-remonitor] [series...]`,
  `jft unmark --kind seasons`, `jft tag-log --kind seasons`. The scan line
  `Sonarr: ... matched to Jellyfin` from M3 is what the marks key on (`SeasonFinding.sonarr_id`).
- 15 new tests (287).

## The reconciliation, exactly

For every series Sonarr reports that is **monitored as a whole** and carries **no
`transcoded*` or `needtranscode` tag**, for every season with files other than specials:

| Season is | Rules say | Action |
|---|---|---|
| monitored | never_played / review_cleanup | **unmonitor** (mark for deletion) |
| unmonitored | never_played / review_cleanup | nothing; it stays marked |
| unmonitored | protected | **re-monitor** ("watched again"; also when a keep rule, favourite or the owner's `keep` tag now protects it), unless `--no-remonitor` |
| unmonitored | insufficient_data, or no finding | nothing; undecided seasons are never touched |

Then the series gets the `deletion` tag if any season is marked after the run, and loses it
if none is **and the toolkit was the one that added it**. A series-level `deletion` the
owner set by hand with every season monitored (Marvel's Iron Fist, The Defenders on the
first dry run) is theirs to remove. Other tags (requester tags, `keep`, `dub`) are never
touched.

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| Series tagged `transcoded*` / `needtranscode` are left alone entirely, even their monitored seasons | Marking their monitored seasons for deletion | On such a series an unmonitored season means "transcoded"; adding toolkit marks would make the two states indistinguishable (My Little Pony already carries `deletion` and `transcoded` together). 0009 kept transcoded seasons untouched; this extends it to the whole series until V0.3 records which seasons were encoded. |
| Series the owner unmonitored as a whole are left alone | Treating every season as marked | Re-monitoring a season there would need the series flag too, a bigger change than "one season". The plan reports them. |
| Rules win on re-monitoring, including the owner's hand-marks | Only re-monitoring when "watched again" literally | Same ruling as movies (0005: the owner let the rules win on 6 hand-set tags). The plan names how many of the re-monitors were hand-marks, and `--no-remonitor` applies the unmonitors alone. A season the owner wants gone regardless of the rules has no mechanism yet; a `delete` exclusion kind is the obvious one if it is ever needed. |
| Pre-existing marks are journalled on the first apply, not on scan | At scan time | The journal records what the toolkit did; "this was here when I arrived" belongs with the first run that acted on the series. `unmark` uses it: it re-monitors only the toolkit's own seasons and removes the tag only where no owner's mark remains. |
| The full-object PUT, as Sonarr's own UI sends it | `POST /api/v3/seasonpass` | The guard can check a PUT body field by field against the last fetch; seasonpass takes monitoring options whose episode-level effects are less transparent. The UI path is the one the owner already relies on. |
| `jft keep --season N` requires a Jellyfin season item | Keying on Sonarr | Exclusions are toolkit state about what people watch; the Jellyfin season is that unit. A Sonarr-only season is a doubt anyway. |
| Local mirror of the change (`sonarr_seasons.monitored`, `sonarr_series.tags`) right after a successful PUT | Waiting for the next scan | The next `jft report` shows `unmonitored` / `deletion_tagged` flags that match Sonarr, as the Radarr path does for tags. |

## Safety recap

The toolkit never deletes a file or a series. Unmonitoring stops Sonarr upgrading or
re-grabbing a season; the files stay until the owner deletes them in Sonarr. Every run
shows the full plan and asks once (`--yes` only skips the prompt, never the plan); `--dry-run`
changes nothing. Jellyfin remains GET-only forever.

## Not done

Transcoding dispositions for seasons (`needtranscode` is read, never written) wait for
V0.3's ladder (0013). The V0.2 milestone write-up and PDF.
