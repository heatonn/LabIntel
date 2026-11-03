# 0002: Persistence (Milestone 2)

Date: 2026-11-03. Status: accepted.

## What changed

`jft scan` without `--dry-run` now saves the snapshot into a local SQLite file
(`jft.db` by default, `--db PATH` to choose). Jellyfin is still only ever read; the
database file is the only thing written. `--dry-run` behaves exactly as before and
creates no file.

New: `src/jft/db/schema.py` (tables), `src/jft/db/store.py` (saving rules),
`policy.libraries` (which libraries to scan), `tests/test_store.py`.

## Decisions

| Decision | Instead of | Why |
|---|---|---|
| SQLAlchemy ORM with `DeclarativeBase` + `Mapped[...]` | Raw `sqlite3` SQL strings | Typed rows the editor can complete, one place to define each table, and the same models will back the FastAPI layer later. The cost is a dependency we already had. |
| `Base.metadata.create_all` for now; Alembic deferred | Alembic from day one | Milestone 3 adds the findings tables, so the schema is not settled. A migration written now would be rewritten in a week. Alembic arrives when the first *change* to an existing table is needed. |
| `UTCDateTime` column type that rejects naive datetimes | Plain `DateTime(timezone=True)` | SQLite stores no timezone; a plain column returns naive values and comparing them with an aware cutoff raises `TypeError` in Milestone 3. The type converts to UTC on write, re-attaches UTC on read, and refuses naive input so the bug cannot enter the database. |
| Select-then-update upsert in one transaction | SQLite `INSERT ... ON CONFLICT` | Portable, readable, and the row counts are small (thousands). Switch to the dialect-specific upsert only if a scan becomes slow to save. |
| A user whose request failed keeps their old state rows | Delete all states for the scan, then insert | Deleting destroys evidence. A failed request is a gap, not "no watches"; the report must still see what was known before. Tested by `test_failed_user_keeps_old_states`. |
| A library is *observed* only if at least one user's request for it succeeded | Treating any scanned library as observed | If every request for a library failed, nothing about it is known. Only observed libraries may change movie links or mark movies missing. |
| `missing_since` only from a complete scan, and only when all of a movie's libraries were observed | Marking missing whenever a movie is absent | A partial scan cannot distinguish "gone" from "not fetched". Marking wrongly would feed a false "disappeared" signal into cleanup. Movies are never deleted. |
| Library links are removed only for movies still present in the snapshot (moved), never for absent ones | Mirroring links exactly | A missing movie keeps its last known library so the report can say where it was. |
| Media sources are mirrored (stale rows removed) | Keeping every source ever seen | Sources are file facts (size, codec), not evidence of viewing. The current state is what matters. |
| `scan_runs` row inserted as `running` first; `interrupted` set at next startup | Writing the run only at the end | A crash mid-scan would leave no trace. `mark_interrupted` runs on every `Store` open; tested by simulating a second process. |
| `policy.libraries` list, default `all` | Scanning every movies-type library | Per setup-notes: scan *Movies* and *Ornelas' Oddities* only, not *Awesome*. Naming a mixed-content library is the explicit opt-in for scanning it. `jft check` shows the result. |
| Movie-to-library is a link table | A `library_id` column on movies | One movie is in both Awesome and Movies on the real server. A column forces a wrong choice. |
| A missing `policy.yaml` is a usage error (exit 2) with a message | A traceback | Same rule as missing settings. |

## Rules for Milestone 3 recorded from setup-notes (not implemented yet)

- Multi-version movies: Jellyfin keeps one watch state per item, so the toolkit cannot tell
  which version was watched. Flag `multi_version`; the owner's intent is that a 4K copy of a
  movie whose HD copy was the one watched can still be a cleanup candidate.
- 4K files (height >= 2160) get half the inactivity window (3 months with the default 6),
  because they cost much more space.
- A manual "Mark played" does set `LastPlayedDate` on this server, so it counts as activity.

## Open

- `DateCreated` reliability is unconfirmed. The oldest titles by `DateCreated` are listed
  in setup-notes for the owner to compare with memory.
