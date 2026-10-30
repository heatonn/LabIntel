# Setup notes

Facts about the real environment. Fill these in during Milestone 0 and 1; don't put secrets here.

## Versions

- Jellyfin version:
- TrueNAS edition and version:
- Jellyfin deployment method (TrueNAS app, custom container, ...):

## Scope

- Number of Jellyfin users (and any disabled ones):
- Movie libraries to include:
- Users to exclude, and why:

## History reliability

- Was any movie library ever re-created or re-imported? When?
- Was the Jellyfin database ever reset or migrated? When?

## Answers to check on the server (Milestone 1)

- Movie with two versions: does watching one change the other's watch state?
- Does a manual "Mark played" set `LastPlayedDate`?
- Does `DateCreated` match when the movie was added to the library?
