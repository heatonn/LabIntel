# 0008: Tagging in Radarr (V0.1.1), implemented

Date: 2026-11-03. Status: accepted. Implements decisions 0005 and 0006.

## What changed

- **The write allowlist.** `http.py` now builds a client with an optional `allow` function:
  GET always passes; any other request passes only if `allow` says so; otherwise
  `ReadOnlyViolation` before the network is touched. Jellyfin's client never passes one.
  `RadarrClient(..., writable_tags={...})` passes one that admits exactly
  `POST /api/v3/tag` with a label from the set, and `PUT /api/v3/movie/editor` whose body is
  only `movieIds` (ints), `tags` (ids the client learned belong to writable labels) and
  `applyTags` in {add, remove}. Everything else (a PUT to `/movie/{id}`, a DELETE, an editor
  body with `monitored`, an unknown tag id, `applyTags: replace`) is refused and tested.
- **`radarr/tags.py`**: `plan_tags` computes the desired set and the difference against the
  tags Radarr reports *right now*; `plan_unmark`; `describe`; `apply_plan` makes one editor
  call per instance per action, journals every row, and mirrors the result into the stored
  tags so the next report reflects it before a rescan.
- **Journal**: `radarr_tag_actions` (migration `0003`): when, instance, Radarr id, title, tag,
  add/remove, the finding's category and sentence at the time, toolkit version, ok/error.
- **Commands**: `jft mark [MOVIE...] [--tag deletion|transcode] [--instance hd|4k] [--dry-run]
  [--yes] [--replace]`, `jft unmark [MOVIE...]`, `jft tag-log`.
- 21 new tests (194).

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| `PUT /api/v3/movie/editor` for tag changes | `PUT /api/v3/movie/{id}` with the full object | The editor body is three keys the guard can check exactly; the full-object form would need the client to remember every movie and diff it. |
| Tag ids must be learned from `GET /tag` (or the POST that created them) before a write | Trusting any integer | The guard cannot know a label from an id; learning the mapping first means a typo cannot tag with the wrong id. |
| Fresh `GET` of Radarr before every plan | Using the tags from the last scan | Hand edits in Radarr must be seen; the plan is a diff against reality, not against memory. |
| Reconcile: add the missing, remove the stale | Add-only | Owner's rule (0005): the tag mirrors the findings; a hand-removed tag comes back; a movie that stops qualifying loses it. |
| `keep` tag strips `deletion` and is reported as skipped | Silent | The owner can see which candidates their keep tags saved. |
| `deletion` and `transcode` are exclusive; `--replace` swaps in one journalled action; a bare conflict blocks the whole run | Partial apply | Owner's rule (0005). Blocking rather than skipping makes the conflict impossible to miss. |
| One confirmation per batch, `--yes` for scripts, `--dry-run` always available | Per-row prompts | Owner's rule: tags are cheap to revert and Radarr is the review surface. |
| A scan older than `max_evidence_age_hours` blocks `mark` | Tagging from stale findings | The plan is only as good as the evidence. |
| `transcode` needs explicit movies | A computed set | The Compression Lab does not exist yet; there is no honest automatic source. |
| Failed instance: its rows are left out of the plan; a write that fails mid-run is journalled with the error and the command exits 1 | Aborting everything | Same evidence rule as the scan; the journal is the truth. |
| Journal rows carry the finding's sentence | Just the action | When a tag is questioned later, the row says why it was set. |
| Stored tags updated after a write | Waiting for the next scan | `jft report` right after `jft mark` should agree with Radarr. |

## What was not done

- No per-file CSV yet; `mark --instance 4k` covers the "only the 4K copy" case for now.
- Reading tags back for *conflict detection* on scan (a row found with both tags by hand) is
  reported by `mark` when it runs, not by `scan`.
