# 0005: Mark for deletion by tagging in Radarr

Date: 2026-11-03. Status: **proposed** (owner's requirement; not implemented; scheduled as
V0.1.1, right after Milestone 4).

## The requirement

From the owner: before anything is ever deleted, the main feature is to tag candidates as
`deletion` in Radarr. The toolkit does not delete files. It marks them where the owner
already manages the library, and deletion happens in Radarr by the owner (or, much later,
by a separately approved milestone with its own journal and recovery).

This fits the blueprint's organising principle (every destructive action needs a
recoverable, explicitly approved workflow) and refines it: tagging is a *reversible,
visible, non-destructive* write, so it is the right first write for the toolkit to make.

## Why it is not in V0.1

V0.1 is read-only, enforced by the GET-only HTTP guard, and that guarantee is what let the
toolkit be run against the live server with no backup. Milestone 4 (the report and
keep/snooze) must land first so there is a reviewed list to tag from. Tagging is then the
first feature of V0.1.1.

## Design (to implement in V0.1.1)

**What gets tagged.** Only movies whose finding is `review_cleanup` or `never_played`, and
only the ones the owner approves. A `protected` or `insufficient_data` movie is never
tagged, and the command refuses if asked. Tagging happens per Radarr row: a multi-version
movie with HD and 4K rows is tagged on the instance the owner chooses, which is how the
"only the 4K copy" case from setup-notes is expressed.

**Approval is proportionate, not ceremonial.** A tag is cheap to revert; a deletion is not.
So the toolkit asks once per batch, not once per movie: `jft mark --tag deletion [--instance
4k] [IDS...]` prints the count and the list (or the first N and a total), then asks for a
single `yes`. A `--yes` flag exists for scripted use. `--dry-run` prints the list and
stops. Nothing is tagged without a current finding (a scan older than
`max_evidence_age_hours` blocks the command).

**The `deletion` tag mirrors the current findings; it is not a one-off action.** Each
`jft mark` run *reconciles*: it adds `deletion` to every approved candidate that lacks it
and removes it from every movie that is no longer a candidate. A `deletion` tag the owner
removed by hand in Radarr is therefore re-applied on the next run if the movie still
qualifies. That is the owner's intent: the tag is a view of the rules, and the way to keep
a movie is to change the rules or to say so with a tag, not to untag it.

**The `keep` tag in Radarr is a protection.** The scan reads each movie's tags from Radarr
(`/api/v3/tag` for names, the movie's `tags` for ids). A row tagged `keep` protects the
movie exactly like a toolkit keep rule (rule 2 in the decision order, reason
`radarr_keep_tag`), so it can never be a candidate and `jft mark` removes any `deletion`
tag from it. Tag names are policy keys: `radarr_keep_tag: keep`,
`radarr_deletion_tag: deletion`, `radarr_transcode_tag: transcode`. Reading tags needs no
new write permission and should land with Milestone 4, before any tagging exists, so the
owner can start marking keeps in Radarr at once.

**Two ways to keep, same effect.** `jft keep` (toolkit database) and the Radarr `keep` tag
both protect; the report shows which one applied. The Radarr tag is the owner's preferred
route because it lives where the deletion decision is made.

**Deletion stays heavier.** If a later milestone ever deletes files, it keeps the full
blueprint workflow: per-item approval bound to a fingerprint, a recoverable copy, a
crash-safe journal. The light approval above is for tags only, because tags are reversible.

**One disposition per file: `deletion` or `transcode`, never both.** Once the Compression
Lab (V0.2) produces a transcoding candidate list, a Radarr row carries at most one of the
toolkit's tags. `jft mark --tag transcode` on a row tagged `deletion` is refused unless
`--replace` is given, in which case the old tag is removed in the same journalled action;
and the reverse. The next scan reads tags back from Radarr, and a row found with both (set
by hand) is reported as a conflict for the owner to resolve, never auto-fixed. Tag names
are policy keys (`radarr_deletion_tag: deletion`, `radarr_transcode_tag: transcode`) so
they can match whatever the owner already uses.

**Reversible.** `jft unmark` removes the tag. Both directions are journalled in a new
`radarr_tag_actions` table: when, which movie, which instance, which tag, added or removed,
the finding's category and explanation at the time, and the toolkit version. The journal is
never deleted.

**The write guard changes shape.** The GET-only hook becomes a per-connector allowlist.
Jellyfin stays GET-only forever. Radarr allows exactly: `POST /api/v3/tag` (create the tag
once if it is missing), and `PUT /api/v3/movie/{id}` or `PUT /api/v3/movie/editor` with a
body that changes *only* the `tags` field. The hook checks the method, the path and, for
the PUT, that the body differs from the current movie only in `tags`. Any other write is
refused before it is sent, exactly as non-GETs are today. Tests prove each refusal.

**What the tag does in Radarr.** Nothing by itself. Radarr's Movie Editor can then filter
by tag and delete with files in one step, which keeps the actual deletion in the tool the
owner already trusts, with Radarr's own confirmation dialog.

**Never Jellyfin.** Jellyfin is not touched. After deletion in Radarr, Jellyfin's next
library scan removes the entry; the toolkit's next scan marks the movie `missing_since` and
the journal row explains why.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Toolkit deletes files directly | Irreversible, bypasses Radarr's bookkeeping, and contradicts the owner's rule. |
| A Jellyfin collection or tag for candidates | Jellyfin stays read-only; Radarr is where deletion will happen, so the mark belongs there. |
| A CSV the owner works through by hand | The report (Milestone 4) already provides that; tagging removes the copy-paste step and gives a journal. |
| Tag immediately from `findings` without approval | Violates "explicit confirmation before anything that changes the server", even for a reversible change. |
| Per-movie approval for tags | Owner's call: a tag is easily reverted in Radarr, so one approval per batch is enough; per-item ceremony is reserved for deletion. |
| Respect a hand-removed `deletion` tag (never re-apply) | Owner's call: the tag mirrors the rules. Keeping a movie is done by changing the criteria or adding `keep`, which the toolkit honours; silently respecting an untag would hide a candidate with no record of why. |
| Allow `deletion` and `transcode` on the same file | Contradictory dispositions; the owner wants exactly one. The toolkit refuses to create the conflict and reports one it finds. |
