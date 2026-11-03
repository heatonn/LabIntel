# 0006: Dispositions are re-evaluated, and popularity protects

Date: 2026-11-03. Status: accepted for Milestone 4 (popularity) and V0.1.1 / V0.2
(disposition changes). Not implemented yet.

## The requirement

From the owner, two things:

1. The criteria for `transcode` and `deletion` must stay adjustable, and a movie's
   disposition must be allowed to change over time: a transcoding candidate today may turn
   out to be a deletion candidate later.
2. A movie that is popular online should be kept even if nobody on the server has watched
   it, because there is a good chance someone will.

## Decisions

**A disposition is a view of the current rules, never a permanent label.** Every
`jft mark` run re-evaluates and reconciles (decision 0005). When the rules or the policy
thresholds change, the next run moves movies between `deletion`, `transcode` and nothing,
and the journal records each move with the finding that caused it. There is no state that
says "this movie is a transcode candidate forever"; only the Compression Lab's measured
results (V0.2) and the policy decide, each time. A movie never carries both tags; when the
verdict changes, the old tag is removed in the same journalled action as the new one is
added. Precedence when both would apply: `keep` beats `transcode` beats `deletion`; a
transcode candidate that stops qualifying for transcoding falls through to the deletion
rules like any other movie.

**Popularity is a protection, with thresholds in the policy.** Radarr already returns, per
movie, TMDB `popularity` and `ratings` (TMDB and IMDB value and vote count). Milestone 4
stores them on `radarr_movies` during the ordinary read-only fetch and adds a rule:

- Rule **4b, `popular`**, after *in progress* and before *recently added*: protected when
  `tmdb_votes >= popular_min_votes` **or** `popularity >= popular_min_popularity`.
  Defaults to start: `popular_min_votes: 5000`, `popular_min_popularity: 50`; both are
  policy keys and both are expected to be tuned against the real list. Setting either to
  `null` disables that half.
- The finding records the values that fired so the sentence can say *"Protected: popular
  (TMDB 12,400 votes, popularity 71)"*, and the report lists popularity on every row so
  the owner can see what a threshold change would do before making it.
- Popularity is a *protection*, not a ranking input: it keeps a movie off the candidate
  list entirely. The planner (V0.4) may later use it for ranking within a category, but
  the owner's intent today is "keep it".

**Why Radarr's numbers and not a new source.** They arrive with data the toolkit already
fetches, need no new key, and TMDB's vote count is a reasonable proxy for "people may
watch this later". Trakt or Jellyseerr request counts could sharpen it later; they are
listed under future connectors, not required now.

**Unwatched but popular is a distinct outcome.** On the owner's library the never-played
bucket is 276 titles; some fraction will be popular films nobody has got to. Those move to
`protected` with reason `popular`, which is the intended effect: the never-played list
shrinks to titles that are both unwatched and obscure.

## Alternatives considered

| Alternative | Why not |
|---|---|
| A permanent per-movie disposition set once | Contradicts the owner's need to move movies between outcomes as criteria change. |
| Popularity as a ranking weight only | The owner wants popular unwatched films kept, not merely listed lower. |
| Fetch popularity from TMDB directly | A new key and rate limits for numbers Radarr already supplies. |
| Fixed thresholds in code | They will be wrong for this library on the first try; policy keys let the owner tune them and the report shows the effect. |
