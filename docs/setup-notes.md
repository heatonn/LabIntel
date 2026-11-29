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
  files, 27 are on `transcoded*` series (transcoded; stay unmonitored forever) and 71 (The
  Rookie S08, ...) are on series with no disposition tag: those are the owner's hand-marked
  **deletion candidates**, re-monitorable if watched. Supernatural, It's Always Sunny and
  Top Gear are unmonitored at the series level with `transcoded`. The toolkit adopts these
  labels (decision 0009). *Correction (scan #7, 4 Nov 2026):* One Piece carries `keep` and
  `transcoded`, so its unmonitored seasons S01-S22 are transcoded, not deletion candidates;
  the rules count 91 transcoded seasons (50 season-level, 41 on the three series-level ones).
- Largest seasons: One Piece S21 (275 GiB), Gurren Lagann S01 (174), Moriarty the Patriot
  S01 (170), Black Clover S01 (116), FMA: Brotherhood S01 (113). Anime first seasons dominate,
  which the first-season tier will keep longer by design.
- Import dates run 2025-04-22 to 2026-11-03: as with Radarr, the earliest cluster is the
  library import, not the true add date.

## Jellyfin shows findings (4 Nov 2026, scan #7)

- The first attempt (scan #6) crashed in the episode-state bulk upsert: 5,000 rows x 9
  columns exceeds SQLite's 32,766-parameter limit. Chunks are 3,000 rows now. The movie,
  Radarr and Sonarr parts of #6 had already been saved; nothing on the server was touched.
- The full scan took **15 minutes** (movies ~1 min, shows ~14 min for 4 libraries x 65 users).
  Acceptable for a nightly run; the light per-user request pattern holds at 11,234 episodes.
- *Shows*: 127 series, 6,014 episodes, 65 of 66 users; *Anime*: 131 series, 5,220 episodes,
  56 of 66 users. 258 series, 702 seasons, 11,234 episodes, **681,225 episode states**
  (7,461 played). `Guest` and `hudson` see fewer series (parental rating limits), like movies.
- **Every Jellyfin series matched a Sonarr one**: 256 by TVDB id, 2 by IMDb id (Death Note,
  Smoking Behind the Supermarket with You: Jellyfin has no TVDB id for those). The 9 Sonarr
  series with no Jellyfin counterpart all have **zero files** (Batman 1966, BattleBots Pro
  League 2026, Tomorrow's Joe, ...): requested but never downloaded, nothing to judge.
- 702 Jellyfin seasons vs 700 Sonarr seasons with files: near one-to-one, so season findings
  can key on Sonarr's (series, season number) and look up Jellyfin's season by number.
- Watch state: 388 seasons have any play at all, 305 seasons have at least one user with
  **3 or more played episodes** (the owner's threshold), 197 have only a resume position
  somewhere. So roughly 400 of the 700 seasons on disk were never watched by anyone.
- Heaviest viewers: Hollyethylene 1,874 played episodes, Quinn 1,022, noah 981, then a long
  tail (Arjun 336, Elijahcornish67 319). As with movies, Hollyethylene's May 2025 plays
  (1,486 episode last-played dates in that month) look like a bulk "mark played".
- Last-played dates run April 2025 to today; the autumn 2026 months show real activity
  (Sept 673, Oct 590). 365 episodes have no premiere date (specials and unmatched episodes);
  the "last season still airing" rule must fall back to Sonarr's `next_airing` for those.
- Largest series by episode count: One Piece 1,180, How It's Made 416, SpongeBob 361,
  South Park 336, Supernatural 327.
- First season findings (M3, same day): 554 protected, 107 never played (1.09 TiB), 11
  review cleanup (184 GiB), 30 doubted (28 for undated plays, 2 Jericho seasons with no
  files). 26 protected seasons over 50 GiB are transcode candidates. Details in decision 0012.
- **Owner's ruling (4 Nov 2026): keep only the top 10% of shows by popularity.** Sonarr's
  IMDb vote counts put that cut at 370,000 (28 series, Breaking Bad down to One Piece).

## What-if over scan #7 (4 Nov 2026): what each protection holds

Candidate pools before: movies 2,309 GiB, seasons 1,409 GiB. GiB held per protection:
recently added 1,460 / 3,828 (movies / seasons), popular 1,265 / 755, favourite 955 / 2,202,
in progress 853 / 2,801, recent activity 435 / 184. Simulated tweaks: inactivity 6 to 4
months +526 / +630; to 3 months +966 / +786; first-season window 12 to 9 +203, to 6 +711;
movie votes 6,500 to 13,400 (top 10%) about +450; shows popularity off only +55; favourites
off (movies) +164; a 3-month grace for never-watched additions +579 / +1,891; favourites
protecting only watched seasons up to +726; stale resume positions +363 / +125. The 28
seasons doubted for undated plays are all protected by something else. The 26 protected
seasons over 50 GiB hold 2,167 GiB: the transcode route. Owner applied the first three
(decision 0013); candidate pools after: movies 3,264 GiB, seasons 2,241 GiB.

## First season marking run (4 Nov 2026, M4)

- `jft mark --kind seasons`, approved by the owner at the prompt: **121 seasons unmonitored**
  (1.8 TiB of never-played and inactive seasons), **3 re-monitored** (Bleach S17 and The
  Rookie S08, favourited; Ghost in the Shell SAC S03, added in July), **54 series tagged
  `deletion`**, 10 pre-existing hand-marks journalled, 0 failures, 178 changes in one batch.
- Left alone by design: 7 series tagged `transcoded*`/`needtranscode` (One Piece,
  Supernatural, Adam Ruins Everything, It's Always Sunny, South Park, Top Gear, My Little
  Pony) and 8 series the owner unmonitored as a whole.
- Verified read-only afterwards: every journal row matches Sonarr's live state; Sonarr now
  has 212 unmonitored seasons with files and 68 series tagged `deletion`.
- Marvel's Iron Fist and The Defenders keep the series-level `deletion` tag the owner set by
  hand; the toolkit only removes tags it added (decision 0014).
- Nothing was deleted. The owner deletes marked seasons in Sonarr when ready; the next
  `jft scan` refreshes the local mirror.
- Later the same day the three rule changes landed (decision 0015: 3-month grace for
  unwatched additions, favourites by season, stale resume positions). Candidate pools:
  movies 3,837 GiB, seasons 3,819 GiB.
- **Second marking runs (4 Nov 2026, after 0015), owner approved both prompts:** Radarr
  208 `deletion` tags added (0 failed; 526 of 1,018 HD movies and 6 of 25 4K now carry it);
  Sonarr 65 seasons unmonitored and 46 series tagged (0 failed; 277 unmonitored seasons with
  files, 114 series tagged). Verified read-only: live state matches the latest journal
  action everywhere. Three movies the first run tagged (Seven Samurai, the two Violet
  Evergarden films) now carry `keep` instead: the owner swapped the tag by hand, the rules
  protect them, and the toolkit left them alone, as designed. Ghost in the Shell SAC S03 was
  re-monitored in the first run (added in July, inside the old window) and unmonitored again
  today (past the 3-month grace): the one flip-flop the rule change caused.

## Users' ruling on shows (24 Nov 2026, decision 0016)

- The owner asked the server's users: **keep a season only while someone is actively
  watching it; otherwise delete the whole show, season 1 included, at once; if someone is
  watching a season, keep the later ones.** Implemented as the frontier rule: seasons before
  the earliest active watcher go, that season and later stay. Popularity no longer holds a
  show (`series_popular_min_votes: null`); favourites are a flag; the grace period is
  measured from the show's newest download. The owner also shortened the grace to 2 months.
- Estimate on scan 9: 281 candidate seasons, 5,543 GiB (was 3,819); 138 of 261 shows go
  entirely, among them The Boys, Dexter, House of the Dragon, True Detective and Arcane.

## Watch-history protection (29 Nov 2026, decision 0020)

- `protect_watched_users: [noah]`: everything noah watched completely is kept, to recommend
  later. On scan 14 that covers 19 movies (193 GiB) and 35 seasons (725 GiB), of which 2
  movies and 21 seasons would otherwise be candidates. The owner also set `protect_partially_watched_users: [noah]` and
  ruled that a season counts as started only from 3 played episodes ("if it's only 1 and I
  want to watch it I'll add it to the watchlist"): 10 seasons qualify, 2 of them otherwise
  candidates (Dr. STONE S04, One-Punch Man S03). No unfinished movies.
- The owner also set `protect_watchlist_users: [noah]`.

## Watchlist protection (29 Nov 2026, decision 0019)

- A watchlist on this server is the per-user **Likes** flag (Jellyfin Enhanced / Tweaks
  plugins): `filters=Likes` returned 40 movies and series for noah. No native endpoint.
- `protect_watchlist_users` in `policy.yaml` names whose watchlist protects; empty today.
  The scan stores every user's list, so adding a name needs no rescan after the first.

## Jellyfin 12.4 and the DNS dropout (28 Nov 2026, decision 0018)

- The server was updated to **Jellyfin 12.4.0**. `jft check` and a full movie pass work
  unchanged against it; no API difference found.
- Scan 13 lost 81 of 132 shows requests to `getaddrinfo failed`: the PC could not resolve
  the public hostname for several minutes mid-scan. Shows run saved as partial, nothing
  marked missing. GETs now retry (2, 10, 30 s) and the sync commands refuse a partial scan.

## Whole-show switch (28 Nov 2026)

- `keep_whole_show_when_watched` (false today): true makes any actively watched season keep
  the entire show, every season before and after; false keeps only the watched season plus
  `seasons_kept_ahead`. Nobody watching still means the whole show goes, either way.

## Popularity switch (27 Nov 2026)

- The owner asked for a yes/no on whether popularity is considered at all:
  `protect_popular` in `policy.yaml` (true today). false skips the popularity rule for
  movies and shows regardless of `popular_min_votes`, `popular_min_popularity` and
  `series_popular_min_votes`, so the thresholds can stay tuned while the rule is off.

## Leaving Soon collection, first runs (25 Nov 2026, decision 0017)

- `jft collection` ran twice. Two Jellyfin facts learned on the real server: `searchTerm`
  on a BoxSet query misses the collection (the client now lists every collection and
  matches the name itself), and a collection's members come back empty unless the query
  carries a user id (the client now reads them as the first administrator). Because the
  name search failed, both runs "created" the collection; Jellyfin de-duplicates by name and
  returned the same id both times, and the second create replaced the contents.
- Verified read-only afterwards: one collection `538a2772...`, **898 items (606 movies,
  292 seasons)**, exactly the findings' candidates; the 38 transcoded seasons the first run
  added are gone.
- **Third season marking run (25 Nov 2026, under 0016 and 0017), owner approved:** 116
  seasons unmonitored, 28 re-monitored, 55 series tagged `deletion`, 13 tags removed, 0
  failed. Verified read-only: every season and tag matches its latest journal action.
  Sonarr now has 333 unmonitored seasons with files and 156 series tagged `deletion`; the
  toolkit's own standing marks are 274 seasons and 142 series. New in this run: seasons more
  than one ahead of a watcher (Breaking Bad S04-S05, Game of Thrones S07-S08, Succession
  S03-S04, SpongeBob S08-S10) and the first whole shows under the users' ruling (The Boys,
  Dexter, House of the Dragon, True Detective, Arcane).

- **Warning band applied (25 Nov 2026):** with `leaving_soon_warning_months: 1` the owner
  ran `jft collection` again: 95 titles added, 0 failed. The collection holds **993 items**
  and a read-only dry run afterwards found nothing to do. From here the collection is a
  month ahead of the marks: what shows there now is what the next month's marks will find.

- **Series roll-up applied (25 Nov 2026):** wholly leaving shows now appear as the show.
  The run removed 294 season entries and added 158 show and season entries; the collection
  holds **857 items** and a read-only dry run afterwards found nothing to do.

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
