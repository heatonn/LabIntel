# 0004: Cleanup rules (Milestone 3)

Date: 2026-11-03. Status: accepted.

## What changed

- **Alembic migrations.** `src/jft/db/migrations/` with the initial revision `0001`. `Store`
  now upgrades a database on open instead of `create_all`; a database made before
  migrations existed is recognised (tables, no version marker) and stamped as `0001`. A
  test proves the migrated schema equals the ORM's.
- **Filename fallback for Radarr matching.** When TMDB and IMDB both miss, the file name is
  compared (case-folded, separator-agnostic). A row matched this way carries
  `matched_by = "filename"`, which the rules surface as the `id_mismatch` flag.
- **`src/jft/facts.py`**: loads every fact the rules need from the database into plain
  values, with provenance (which users were actually checked, which failed).
- **`src/jft/rules.py`**: `evaluate(facts, context, policy) -> Finding`. Pure. 26 regression
  tests in `tests/test_rules.py`.
- **`jft findings`**: a summary per category plus `--show CATEGORY` to list titles with
  their one-line explanations. Reads the local database only.
- Policy keys `uhd_inactivity_months` (3) and `uhd_min_height` (2160).
- 46 new tests (148 total).

## The decision order

Doubt first, then every protection, then activity. A later check never overrides an earlier
one, so a keep rule cannot be beaten by a large file size and a failed request cannot be
beaten by a long silence.

1. **Insufficient data**: no usable scan, or scan older than `max_evidence_age_hours`;
   movie missing from the server; any in-scope user's request for one of its libraries
   failed; no in-scope user could be checked; a user has `played` or a play count but no
   date.
2. **Protected, keep / snooze**: an active exclusion (snooze not yet expired).
3. **Protected, favorite**: any in-scope user favorited it (`protect_favorites`).
4. **Protected, in progress**: any in-scope user has a resume position
   (`protect_in_progress`).
5. **Protected, recently added**: date added on or after the cutoff.
6. **Protected, recent activity**: latest `last_played_at` on or after the cutoff. Exactly
   on the cutoff protects; a candidate must be strictly older.
7. **Never played**: no in-scope user has any playback indication.
8. **Review cleanup**: everything else.

Flags never change a category: `uhd`, `multi_version`, `unmanaged` (no Radarr row),
`id_mismatch` (matched by filename), `users_excluded`, `date_created_earlier`.

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| Migrations now, with a stamp for pre-migration files | Deleting `jft.db` and starting over | The owner's database already holds two real scans and the `first_seen_at` clock. Stamping keeps it. |
| Migration files use `sa.DateTime`, not the ORM's `UTCDateTime` | Importing the ORM type into migrations | A migration must not depend on today's models; the DDL is identical. |
| Date added = earliest Radarr file import, else `first_seen_at`; Jellyfin `DateCreated` never | Using `DateCreated` | `DateCreated` is file mtime and years too early for some titles. Both chosen sources err *later*, which protects longer: the safe direction. |
| 4K gets its own window (3 months) | One window for everything | Owner's call: 4K files cost several times the space. A movie is 4K if any file or Radarr row is 2160p or taller. |
| Multi-version is a flag, not a per-file finding | One finding per file | Jellyfin keeps one watch state per item, so which version was watched is unknowable. The report (Milestone 4) will show the 4K file as the reviewable part. |
| `users_checked` comes from coverage, not from state rows | Counting state rows | A user with no access to a library is out of scope for that movie, not a gap; a user whose request failed is a gap. Only coverage tells them apart. |
| Doubt beats protection; protection beats activity | Scoring everything together | A number cannot explain itself. The first reason that fires is the explanation. |
| Exact cutoff is protected | Strictly-after | Ties go to the movie. |
| `evaluate` is pure and takes `eval_time` | Reading the clock inside | Every test pins the date, including the leap-year and month-end cases. |
| Explanations are built in the rules, not in the report | Formatting later | The sentence is part of the finding's evidence and must match the reason codes. |
| Exclusions are marked removed, never deleted | Deleting rows | The history of what was kept and why is part of the audit trail. |

## Open for Milestone 4

- The report's handling of `multi_version` + `uhd`: list the 4K file as reviewable with the
  caveat shown.
- Per-account weighting (ranking only) if the owner still wants it.
- `id_mismatch` titles should be listed separately as "fix in Jellyfin".
