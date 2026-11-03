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

**Explicit approval, every time.** `jft mark --tag deletion [--instance 4k] [IDS...]` prints
exactly which movies on which instance will be tagged, then asks for a typed `yes`. A
`--yes` flag exists for scripted use but is never the default. `--dry-run` prints the list
and stops. Nothing is tagged without a current finding (a scan older than
`max_evidence_age_hours` blocks the command).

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
