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

## Radarr findings (3 Nov 2026, scan #2)

- Radarr HD: 1018 movies (946 with a file), v6.2.1. Radarr 4K: 25 movies (18 with a file).
- 938 of 951 Jellyfin movies link to a Radarr row. 16 have both an HD and a 4K row
  (Jellyfin shows 18 with more than one media source, so two multi-version titles are
  HD-only variants).
- **Radarr's file import dates cluster in Apr-May 2025**: that is when the existing library
  was imported into Radarr, not when those files were added. 838 of 951 pairs agree with
  Jellyfin's `DateCreated` within 30 days; the 113 that differ are all older titles. So for
  anything that predates Radarr, neither source knows the true add date. Radarr's date errs
  *later* (safer: it protects for longer); Jellyfin's errs *earlier* (unsafe). The rule in
  decision 0003 stands: Radarr file date, else `first_seen_at`.
- **Jellyfin has misidentified several titles.** 13 Jellyfin movies have no Radarr match and
  13 Radarr files have no Jellyfin match, and most are the same files with different IDs:
  Jellyfin says "Godzilla, King of the Monsters! (1956)" where Radarr has the 2019 film;
  "Private House of the SS (1977)" vs Radarr's "House (1977)"; "Mother (2016)" vs "mother!
  (2017)"; "The Raid (2012)" with two different TMDB ids; "Mechanic: Resurrection", "Her
  Story", "Seal Team Eight" likely likewise. Three Jellyfin titles have no provider IDs at
  all (Blacks and UFOs, No Partial Credit, Primetime). Fix in Jellyfin via Identify; the
  toolkit should match by filename as a fallback and flag `id_mismatch` so the report lists
  these.

## Decisions from the first findings run (3 Nov 2026)

- Hollyethylene's run of plays on 6-17 May 2025 (a dozen titles on consecutive days, right
  at the Radarr import) **counts as real viewing**. No date-range or per-account exception;
  those titles stay review candidates on the ordinary rule.

## Shows (V0.2), owner's rulings 3 Nov 2026

- One Sonarr instance manages both the *Shows* and *Anime* libraries (no 4K instance).
- Findings are **per season**, so someone slowly working through a show keeps the season they
  are on while earlier/later seasons can be judged on their own.
- **First seasons are kept longer** than the rest. Later seasons can be deleted and
  re-requested if someone wants them again.
- Order of work: Shows (V0.2), then Compression Lab + VMAF (V0.3), then the web UI (V0.4).
- First tagging run on movies (3 Nov 2026): 326 `deletion` tags added, 6 hand-set ones removed
  because the rules protect those titles (owner chose to let the rules win).

## Sonarr findings (3 Nov 2026, scan #5)

- 267 series (220 standard, 47 anime; 183 ended, 81 continuing, 2 upcoming, 1 deleted),
  1,213 seasons, 700 with files, **12.74 TiB on disk**: shows are a bigger pool than movies.
- 247 first seasons and 198 last seasons have files; 10 seasons are still airing; 4 specials
  seasons have files.
- **98 seasons with files are already unmonitored** by the owner. The toolkit must record
  these as pre-existing and never re-monitor them (decision 0009).
- Sonarr series carry **requester tags** (`1-noah`, `42-jerryluvsrice`, `9-hollyethylene`,
  ...), evidently set by Jellyseerr; Radarr has the same on some movies. That says who asked
  for a show without a Jellyseerr connector. Candidate for an M3 flag/rule: the requester's
  own watch state is more telling than the average user's.
- **Existing disposition tags on series:** `deletion` 14, `transcoded` 4,
  `transcodedgoodqual` 1, `needtranscode` 1, `keep` 2, `dub` 2. The owner unmonitors
  transcoded seasons so Sonarr does not re-download them. Of the 98 unmonitored seasons with
  files, 27 are on `transcoded*` series (transcoded; stay unmonitored forever) and 71 (One
  Piece S01-S22, The Rookie S08, ...) are on series with no disposition tag: those are the
  owner's hand-marked **deletion candidates**, re-monitorable if watched. Supernatural, It's
  Always Sunny and Top Gear are unmonitored at the series level with `transcoded`.
  The toolkit adopts these labels (decision 0009).
- Largest seasons: One Piece S21 (275 GiB), Gurren Lagann S01 (174), Moriarty the Patriot
  S01 (170), Black Clover S01 (116), FMA: Brotherhood S01 (113). Anime first seasons dominate,
  which the first-season tier will keep longer by design.
- Import dates run 2025-04-22 to 2026-11-03: as with Radarr, the earliest cluster is the
  library import, not the true add date.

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
