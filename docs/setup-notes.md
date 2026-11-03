# Setup notes

Facts about the real environment. Fill these in during Milestone 0 and 1; don't put secrets here.

## Versions

- Jellyfin version:
- TrueNAS edition and version:
- Jellyfin deployment method (TrueNAS app, custom container, ...):

## Scope

- Number of Jellyfin users (and any disabled ones):
- Movie libraries to include:
- Users to exclude, and why: none for now. All accounts count, including shared, test and
  disabled ones (`user_scope: all`). Per-account weighting may come later; see the plan.

## History reliability

- Was any movie library ever re-created or re-imported? When?
- Was the Jellyfin database ever reset or migrated? When?

## Answers to check on the server (Milestone 1)

- Movie with two versions: does watching one change the other's watch state?
- Does a manual "Mark played" set `LastPlayedDate`?
- Does `DateCreated` match when the movie was added to the library?
- `jft check` decides library access from each user's policy (`EnableAllFolders` /
  `EnabledFolders` matched against the library's `ItemId`). Do the "visible to N users" counts
  match what each user actually sees in Jellyfin?
- Does `jft scan --dry-run` report the same movie count per library as the Jellyfin dashboard?
