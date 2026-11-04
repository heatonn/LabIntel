# 0013: Tighter windows, and transcoding as the lenient tier (owner, 4 Nov 2026)

Date: 2026-11-04. Status: policy changes accepted; the transcode tier is the design for
V0.3, to be refined when the Compression Lab exists.

## The request

The owner wants more space back. A read-only what-if over scan #7 measured what each
protection holds and what each tweak frees (numbers in `docs/setup-notes.md`). Three policy
changes were applied; three rule changes were recommended and are listed under "Not done".

## Policy changes applied

| Key | Was | Now | Frees (scan #7) |
|---|---|---|---|
| `inactivity_months` | 6 | 4 | 526 GiB movies, 630 GiB seasons |
| `first_season_inactivity_months` | 12 | 9 | 203 GiB seasons |
| `popular_min_votes` (movies, TMDB) | 6,500 (top 25%) | 13,400 (top 10%, Green Book is the last in) | about 450 GiB movies |

Candidate pools after the change: movies 3,264 GiB (319 never played, 138 review cleanup),
seasons 2,241 GiB (149 never played, 32 review cleanup). Before: 2,309 and 1,409.

The shows popularity cut (0012) was already the top 10%; movies now match it.

## Ruling: transcoding is the lenient tier

The owner (4 Nov 2026): "we will have more lenient rules to signify transcoding. I think I
will make the 1st season to transcode after 4 months but to only delete it after 9." So
every window becomes a pair: a shorter one after which an item is a **transcode candidate**,
a longer one after which it is a **deletion candidate**. Transcoding is reversible in spirit
(the title stays watchable) and so can be triggered sooner; deletion keeps the longer
window the owner is comfortable with.

Design for V0.3 (see 0009 and the roadmap in `docs/v0.1-plan.md`):

- **Paired policy keys.** `transcode_inactivity_months` beside `inactivity_months`,
  `first_season_transcode_months` beside `first_season_inactivity_months`, and the 4K pair.
  Proposed starting values: 2 / 4 for movies, 4 / 9 for first seasons, 2 / 4 for inner
  seasons. One ladder per item: age since the last engaged activity (or since the add date
  when never watched) is compared with the transcode window first, then the deletion window.
- **A disposition, not a new category.** Findings keep the four categories and gain a
  `disposition` field: `none`, `transcode` or `deletion`. `review_cleanup` and
  `never_played` past the deletion window carry `deletion`; items past the transcode window
  but inside the deletion window are `protected` by activity *with* `disposition: transcode`.
  Popular titles are never `deletion`, only `transcode` (0009). Favourites, keep rules, keep
  tags and in-progress items are `none`. A title carries one disposition at a time (0005).
- **Never transcode twice.** A `transcoded*` tag (Sonarr) or the `transcode` tag with a
  recorded encode (Radarr) blocks a second transcode; the smaller file then simply ages
  toward the deletion window like anything else.
- **Size and quality gates before the ladder decides.** Transcoding only pays when the file
  is large for what it is: the `large` flag for seasons (`large_season_gib`) and a
  bitrate-per-pixel check from ffprobe for movies. A file already at a sane bitrate goes
  straight to the deletion ladder; there is nothing to shrink.
- **Marking is the same mechanism as today.** Radarr: the `transcode` tag. Sonarr: unmonitor
  the season and tag the series `needtranscode`; after the encode, `transcoded`. One
  approval per batch, journalled, reconciled two ways.

## Not done (recommended rule changes, each needs code, tests and a note)

1. A grace period for additions nobody has watched (`unwatched_grace_months`, proposed 3):
   frees 579 GiB movies and 1,891 GiB seasons. The biggest lever found.
2. Series favourites protect only the seasons a fan engaged with, plus the next one:
   726 GiB of favourite-protected seasons were never watched by anyone.
3. A resume position older than the window stops protecting: 363 GiB movies, 125 GiB seasons.
