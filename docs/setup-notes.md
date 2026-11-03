# Setup notes

Facts about the real environment. Fill these in during Milestone 0 and 1; don't put secrets here.

## Versions

- Jellyfin version: 10.11.11
- TrueNAS edition and version: Truenas CORE Community 25.04.0
- Jellyfin deployment method (TrueNAS app, custom container, ...): Truenas APP

## Scope

- Number of Jellyfin users (and any disabled ones): ~66
- Movie libraries to include: Movies and Ornealas Oddities only 
- Users to exclude, and why: none for now. All accounts count, including shared, test and
  disabled ones (`user_scope: all`). Per-account weighting may come later; see the plan.

## History reliability

- Was any movie library ever re-created or re-imported? When? I do not know
- Was the Jellyfin database ever reset or migrated? When? Migrated about 2 months ago but the server was offline and nothing seemed to change

## Answers to check on the server (Milestone 1)

- Movie with two versions: does watching one change the other's watch state? If HD is only one watched then 4K can still be removed. For now have half time requirements for 4K movies as they take up much more space
- Does a manual "Mark played" set `LastPlayedDate`? Yes for now
- Does `DateCreated` match when the movie was added to the library? I am not sure, but you can ask me questions about what the first movies on the server were and I can try to answer to see if its consistent with date created
  - Checked 3 Nov 2026 from the dry-run snapshot. Oldest by `DateCreated`: Videodrome
    (2010-12-19), Stopmotion (2011-04-19), The Taking of Deborah Logan (2014-10-26), Army of
    Darkness (2015-11-16). Stopmotion is a 2024 film, so a 2011 date is impossible: Jellyfin is
    using the file's modification time, not when it was added. Newest five are 28-30 Oct 2026,
    which looks right. **Conclusion: `DateCreated` is not reliable on its own.** The toolkit
    records its own `first_seen_at` per movie from the first saved scan; Milestone 3 should treat
    a `DateCreated` older than `first_seen_at` with suspicion and prefer `first_seen_at` once
    the database has history.
- `jft check` decides library access from each user's policy (`EnableAllFolders` /
  `EnabledFolders` matched against the library's `ItemId`). Do the "visible to N users" counts
  match what each user actually sees in Jellyfin? I am pretty sure
- Does `jft scan --dry-run` report the same movie count per library as the Jellyfin dashboard? Yes
