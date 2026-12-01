"""Generate docs/cleanup-rules.html: both rule ladders as static SVG plus the knob tables.

Run after a rules or policy change:  .venv/Scripts/python scripts/gen_rules_page.py
The page is also published as the "Cleanup Rules" artifact; republish it from the file.
"""

import html
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "docs" / "cleanup-rules.html"
AS_OF = "29 November 2026 (decisions 0016 to 0020)"

# (lines of rule text, outcome, knob text or None)
MOVIES = [
    (
        [
            "Doubt: no scan or a stale one, missing from",
            "the server, a failed user, a play with no date",
        ],
        "doubt",
        "max_evidence_age_hours 48",
    ),
    (
        ["Keep rule or snooze from jft keep / snooze,", "or the keep tag in Radarr"],
        "protected",
        "radarr_keep_tag keep",
    ),
    (
        ["On the watchlist of a user the policy names"],
        "protected",
        "protect_watchlist_users [noah]",
    ),
    (
        ["A named user watched it completely, or (partial", "list) started it and never finished"],
        "protected",
        "protect_watched_users [noah] · protect_partially_watched_users [noah]",
    ),
    (["Favourited by any in-scope user"], "protected", "protect_favorites true"),
    (
        ["Resume position whose last play is inside", "the window (or has no date)"],
        "protected",
        "protect_in_progress true",
    ),
    (
        ["Popular on TMDB: votes or popularity score", "at or above the threshold"],
        "protected",
        "popular_min_votes 13,400 · popular_min_popularity 50",
    ),
    (
        ["Added within the grace period", "(Radarr import date)"],
        "protected",
        "unwatched_grace_months 2",
    ),
    (
        ["Last play on or after the cutoff"],
        "protected",
        "inactivity_months 4 · uhd_inactivity_months 3",
    ),
    (["No playback by anyone"], "never", None),
    (["Otherwise: watched, but not since the cutoff"], "review", None),
]

SEASONS = [
    (
        [
            "Doubt: the movie list, plus no files in Sonarr,",
            "files Jellyfin has not indexed, no season number",
        ],
        "doubt",
        "max_evidence_age_hours 48",
    ),
    (
        [
            "Season keep rule or snooze, or the keep tag",
            "on the series in Sonarr (holds the whole show)",
        ],
        "protected",
        "sonarr_keep_tag keep",
    ),
    (
        [
            "On the watchlist of a user the policy names",
            "(a watchlisted series holds every season)",
        ],
        "protected",
        "protect_watchlist_users [noah]",
    ),
    (
        [
            "A named user watched every episode, or (partial",
            "list) started the season and never finished",
        ],
        "protected",
        "protect_watched_users [noah] · protect_partially_watched_users [noah]",
    ),
    (
        ["The show's newest download is inside the", "grace period (holds the whole show)"],
        "protected",
        "unwatched_grace_months 2",
    ),
    (
        ["Popular: the series' IMDb votes in Sonarr", "(off unless the policy sets a number)"],
        "protected",
        "series_popular_min_votes null",
    ),
    (
        [
            "Someone is actively watching this season:",
            "a play inside the window, or a resume position",
        ],
        "protected",
        "inactivity_months 4 · active_min_episodes_played 1",
    ),
    (
        [
            "Within the seasons kept ahead of a watcher",
            "(on S2 with 1 ahead: S3 stays), or specials",
        ],
        "protected",
        "seasons_kept_ahead 1",
    ),
    (
        [
            "Nobody ever watched it: no one reached the",
            "episode threshold (sampled_only if someone tried)",
        ],
        "never",
        "season_min_episodes_played 3",
    ),
    (
        [
            "Otherwise: watched once, but the show is idle, every",
            "watcher is past it, or it is too far ahead of them",
        ],
        "review",
        None,
    ),
]

OUTCOME = {
    "doubt": ("insufficient data", "o-doubt"),
    "protected": ("protected", "o-prot"),
    "never": ("never played", "o-never"),
    "review": ("review cleanup", "o-review"),
}

W = 620
RUNG_H = 74
GAP = 30
TOP = 16
NUM_X = 20
RECT_X = 42
RECT_W = 352
PILL_X = 452
PILL_W = 150


def ladder(rules, label):
    n = len(rules)
    height = TOP + n * RUNG_H + (n - 1) * GAP + 12
    parts = [
        f'<svg viewBox="0 0 {W} {height}" role="img" aria-label="{label}: the rules in order; the first that applies decides" xmlns="http://www.w3.org/2000/svg">',
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="currentColor"/></marker></defs>',
    ]
    for i, (lines, outcome, knob) in enumerate(rules):
        y = TOP + i * (RUNG_H + GAP)
        cy = y + RUNG_H / 2
        oname, ocls = OUTCOME[outcome]
        parts.append(f'<g class="rung {ocls}">')
        parts.append(f'<circle cx="{NUM_X}" cy="{cy:.0f}" r="13" class="num"/>')
        parts.append(
            f'<text x="{NUM_X}" y="{cy + 4:.0f}" text-anchor="middle" class="numtext">{i + 1}</text>'
        )
        parts.append(
            f'<rect x="{RECT_X}" y="{y}" width="{RECT_W}" height="{RUNG_H}" rx="8" class="box"/>'
        )
        parts.append(
            f'<rect x="{RECT_X}" y="{y}" width="5" height="{RUNG_H}" rx="2" class="stripe"/>'
        )
        ty = y + 22 if len(lines) == 2 or knob else y + 30
        for j, line in enumerate(lines):
            parts.append(
                f'<text x="{RECT_X + 16}" y="{ty + j * 17}" class="rule">{html.escape(line)}</text>'
            )
        if knob:
            ky = y + RUNG_H - 12
            parts.append(
                f'<text x="{RECT_X + 16}" y="{ky}" class="knob">{html.escape(knob)}</text>'
            )
        ax1 = RECT_X + RECT_W
        parts.append(
            f'<line x1="{ax1}" y1="{cy:.0f}" x2="{PILL_X - 4}" y2="{cy:.0f}" class="edge" marker-end="url(#arr)"/>'
        )
        parts.append(
            f'<text x="{(ax1 + PILL_X) / 2:.0f}" y="{cy - 6:.0f}" text-anchor="middle" class="edgelabel">yes</text>'
        )
        parts.append(
            f'<rect x="{PILL_X}" y="{cy - 15:.0f}" width="{PILL_W}" height="30" rx="15" class="pill"/>'
        )
        parts.append(
            f'<text x="{PILL_X + PILL_W / 2:.0f}" y="{cy + 5:.0f}" text-anchor="middle" class="pilltext">{oname}</text>'
        )
        if i < n - 1:
            mx = RECT_X + RECT_W / 2
            parts.append(
                f'<line x1="{mx:.0f}" y1="{y + RUNG_H}" x2="{mx:.0f}" y2="{y + RUNG_H + GAP - 3}" class="edge" marker-end="url(#arr)"/>'
            )
            parts.append(
                f'<text x="{mx + 8:.0f}" y="{y + RUNG_H + GAP / 2 + 4:.0f}" class="edgelabel">no</text>'
            )
        parts.append("</g>")
    parts.append("</svg>")
    return "\n".join(parts)


KNOBS = [
    (
        "inactivity_months",
        "4",
        "Both",
        "The window: for movies, how long a watched film stays; for shows, how recent a play must be to count as actively watching.",
    ),
    (
        "unwatched_grace_months",
        "2",
        "Both",
        "How long a new addition stays protected. For shows, measured from the show's newest download and holding the whole show.",
    ),
    (
        "uhd_inactivity_months",
        "3",
        "Movies",
        "The window for 4K files (height at or above uhd_min_height 2160).",
    ),
    ("popular_min_votes", "13,400", "Movies", "TMDB votes; the top 10% of this library."),
    (
        "popular_min_popularity",
        "50",
        "Movies",
        "TMDB popularity score; either threshold alone protects. null disables.",
    ),
    (
        "series_popular_min_votes",
        "null",
        "Seasons",
        "IMDb votes as Sonarr reports them. Off: a show nobody is watching goes however popular it is. 370,000 was the top 10%.",
    ),
    (
        "active_min_episodes_played",
        "1",
        "Seasons",
        "Episodes played inside the window for a user to count as actively watching (a resume position also counts).",
    ),
    (
        "season_min_episodes_played",
        "3",
        "Seasons",
        "Episodes a user must have played for a season to count as watched in its history, or all of a shorter one.",
    ),
    (
        "seasons_kept_ahead",
        "1",
        "Seasons",
        "Seasons kept after the one a watcher is on. On S2 with 1: S2 and S3 stay, S4 and later go; Jellyseerr re-requests them.",
    ),
    (
        "keep_whole_show_when_watched",
        "false",
        "Seasons",
        "true: anyone actively watching any season keeps the entire show. false: only the watched season plus seasons_kept_ahead stay.",
    ),
    (
        "jellyfin_leaving_soon_collection",
        "Leaving Soon",
        "Both",
        "The Jellyfin collection jft collection fills with what is about to leave; null disables it.",
    ),
    (
        "leaving_soon_warning_months",
        "1",
        "Both",
        "How far ahead of the marks the collection runs: every window is shortened by this, so a title shows up a month before it becomes a candidate.",
    ),
    ("large_season_gib", "50", "Seasons", "Flags transcode candidates; changes no verdict."),
    (
        "protect_watchlist_users",
        "[noah]",
        "Both",
        "Usernames whose watchlist protects: anything on it is never a candidate. Empty switches the rule off.",
    ),
    (
        "protect_watched_users",
        "[noah]",
        "Both",
        "Usernames whose completed watches are kept for good: a movie played through, a season with every episode played.",
    ),
    (
        "protect_partially_watched_users",
        "[noah]",
        "Both",
        "Usernames whose unfinished titles are kept with no time limit: a movie with a resume position, or a season with at least 3 episodes played but not all.",
    ),
    (
        "protect_popular",
        "true",
        "Both",
        "Whether popularity counts at all. false switches the rule off for movies and shows, whatever the vote thresholds say.",
    ),
    (
        "protect_favorites",
        "true",
        "Movies",
        "Switch the favourite rule off. Favourites no longer keep a season; they show as a flag.",
    ),
    (
        "protect_in_progress",
        "true",
        "Both",
        "Movies: the resume rule. Shows: whether a resume position counts as actively watching.",
    ),
    ("max_evidence_age_hours", "48", "Both", "Older scans are doubt, not evidence."),
    (
        "radarr_keep_tag / sonarr_keep_tag",
        "keep",
        "Both",
        "The tag that protects like a keep rule; on a series it holds the whole show.",
    ),
]

FLAGS_M = [
    ("uhd", "a 4K file, judged on the shorter window"),
    ("multi_version", "more than one file or Radarr row"),
    ("unmanaged", "no Radarr row: added outside Radarr"),
    ("id_mismatch", "Radarr and Jellyfin identified the file differently"),
    ("stale_resume", "a resume position older than the window"),
    ("users_excluded", "the policy leaves some users out"),
    ("date_created_earlier", "Jellyfin's DateCreated predates the import by over a month"),
]
FLAGS_S = [
    ("large", "over large_season_gib: a transcode candidate"),
    ("sampled", "someone played fewer than the threshold"),
    ("favorited", "a user favourited the series (no longer a protection)"),
    ("stale_resume", "a resume position with no play inside the window"),
    ("unmonitored", "already unmonitored in Sonarr"),
    ("transcoded", "unmonitored on a series tagged transcoded*"),
    ("needtranscode / deletion_tagged", "the series carries that tag"),
    ("episode_count_mismatch", "double-episode files; Jellyfin and Sonarr count differently"),
    ("unmanaged / id_mismatch", "no Sonarr series, or matched by folder name"),
]


def table(rows, cols):
    head = "".join(f"<th>{c}</th>" for c in cols)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def flags(rows):
    return "".join(
        f"<li><code>{html.escape(k)}</code><span>{html.escape(v)}</span></li>" for k, v in rows
    )


page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cleanup Rules</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&family=Bricolage+Grotesque:opsz,wght@12..96,500;12..96,700&display=swap" rel="stylesheet">
<style>
:root {{
  /* Two decision ladders side by side, a knob table under them. Ink on paper, outcome hues by role. */
  --paper: #f7f6f2;
  --ink: #1d2230;
  --muted: #5d6474;
  --line: #d9d6cd;
  --card: #ffffff;
  --doubt: #6b7280;
  --prot: #1f7a63;
  --never: #b7791f;
  --review: #b3432b;
  --accent: #2a4c8f;
  --font-display: "Bricolage Grotesque", "Segoe UI", system-ui, sans-serif;
  --font-body: "IBM Plex Sans", "Segoe UI", system-ui, sans-serif;
  --font-mono: "IBM Plex Mono", Consolas, "Courier New", monospace;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    color-scheme: dark;
    --paper: #161922; --ink: #e8e6df; --muted: #a2a7b3; --line: #353a47; --card: #1f2330;
    --doubt: #9aa0ad; --prot: #4cc39f; --never: #e0a84a; --review: #e9765a; --accent: #8fb0f0;
  }}
}}
:root[data-theme="dark"] {{
  color-scheme: dark;
  --paper: #161922; --ink: #e8e6df; --muted: #a2a7b3; --line: #353a47; --card: #1f2330;
  --doubt: #9aa0ad; --prot: #4cc39f; --never: #e0a84a; --review: #e9765a; --accent: #8fb0f0;
}}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; }}
body {{ background: var(--paper); color: var(--ink); font-family: var(--font-body); line-height: 1.45; padding: 32px 16px 56px; }}
main {{ max-width: 1320px; margin: 0 auto; }}
h1 {{ font-family: var(--font-display); font-weight: 700; font-size: clamp(30px, 4vw, 44px); margin: 0 0 6px; text-wrap: balance; letter-spacing: -0.01em; }}
h2 {{ font-family: var(--font-display); font-weight: 500; font-size: 22px; margin: 0 0 10px; text-wrap: balance; }}
h3 {{ font-size: 15px; font-weight: 600; margin: 0 0 8px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }}
.lede {{ color: var(--muted); max-width: 70ch; margin: 0 0 24px; }}
.lede strong {{ color: var(--ink); font-weight: 600; }}
.ideas {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; margin: 0 0 32px; }}
.idea {{ background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; }}
.idea b {{ display: block; margin-bottom: 4px; }}
.idea p {{ margin: 0; color: var(--muted); font-size: 14px; }}
.ladders {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 28px; align-items: start; margin-bottom: 36px; }}
figure {{ margin: 0; background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 18px 18px 12px; overflow-x: auto; }}
figure svg {{ width: 100%; max-width: 100%; height: auto; display: block; color: var(--ink); }}
figcaption {{ font-size: 13px; color: var(--muted); margin-top: 10px; }}
.legend {{ display: flex; flex-wrap: wrap; gap: 10px 18px; font-size: 13px; color: var(--muted); margin: 0 0 18px; }}
.legend span::before {{ content: ""; display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px; vertical-align: -1px; background: var(--c); }}
.num {{ fill: var(--card); stroke: var(--ink); stroke-width: 1.2; }}
.numtext {{ font: 500 12px var(--font-mono); fill: var(--ink); }}
.box {{ fill: var(--paper); stroke: var(--line); stroke-width: 1; }}
.rule {{ font: 500 13px var(--font-body); fill: var(--ink); }}
.knob {{ font: 400 11.5px var(--font-mono); fill: var(--accent); }}
.edge {{ stroke: var(--muted); stroke-width: 1.2; fill: none; color: var(--muted); }}
.edgelabel {{ font: 400 11px var(--font-body); fill: var(--muted); }}
.pill {{ fill: var(--c); opacity: 0.16; }}
.pilltext {{ font: 600 12px var(--font-body); fill: var(--c); }}
.stripe {{ fill: var(--c); }}
.o-doubt {{ --c: var(--doubt); }}
.o-prot {{ --c: var(--prot); }}
.o-never {{ --c: var(--never); }}
.o-review {{ --c: var(--review); }}
.tables {{ display: grid; grid-template-columns: 1fr; gap: 28px; }}
.flags {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 20px; }}
ul.flaglist {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }}
ul.flaglist li {{ display: grid; grid-template-columns: minmax(150px, auto) 1fr; gap: 10px; font-size: 14px; align-items: baseline; }}
ul.flaglist code {{ font-family: var(--font-mono); font-size: 12.5px; color: var(--accent); }}
ul.flaglist span {{ color: var(--muted); }}
table {{ border-collapse: collapse; width: 100%; font-size: 14px; background: var(--card); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }}
th, td {{ text-align: left; padding: 9px 12px; border-top: 1px solid var(--line); vertical-align: top; }}
th {{ font-size: 12px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); border-top: 0; }}
td:first-child {{ font-family: var(--font-mono); font-size: 12.5px; color: var(--accent); white-space: nowrap; }}
td:nth-child(2) {{ font-family: var(--font-mono); font-variant-numeric: tabular-nums; white-space: nowrap; }}
.wrap {{ overflow-x: auto; }}
.note {{ font-size: 14px; color: var(--muted); max-width: 80ch; margin-top: 14px; }}
.note code {{ font-family: var(--font-mono); font-size: 12.5px; }}
@media (max-width: 420px) {{ body {{ padding: 20px 16px 40px; }} figure {{ padding: 12px; }} }}
</style>
</head>
<body>
<main>
<h1>Cleanup Rules</h1>
<p class="lede">Policy as of {AS_OF}. Each ladder is read top to bottom: <strong>the first rule that applies decides</strong>, and nothing below it can override. Values in blue are the knobs in <code>policy.yaml</code>. Never played and review cleanup are the candidates that <code>jft mark</code> acts on. The Leaving Soon collection runs a month ahead: <code>jft collection</code> judges with every window one month shorter, so a title appears there a month before it becomes a candidate. Nothing is ever deleted by the toolkit.</p>

<div class="ideas">
  <div class="idea"><b>Shows are judged as a whole</b><p>A season is kept only while someone is actively watching it. If nobody is, the whole show goes at once, season 1 and specials included. If someone is on season N, that season and the next one stay; the seasons they are past, and the ones further ahead, go. Jellyseerr re-requests the next season as they finish.</p></div>
  <div class="idea"><b>Actively watching versus watched</b><p>Actively watching is a play inside the 4-month window (one episode is enough by default) or a resume position. Watched, for the history that tells never played from review cleanup, takes 3 episodes; fewer is sampling.</p></div>
  <div class="idea"><b>Dates come from Radarr and Sonarr</b><p>"Added" is the import date on the download server, never Jellyfin's DateCreated, which is a file timestamp. For a show the grace period runs from its newest download and holds every season.</p></div>
</div>

<div class="legend">
  <span class="o-doubt">insufficient data: no verdict, left alone</span>
  <span class="o-prot">protected: kept</span>
  <span class="o-never">never played: candidate</span>
  <span class="o-review">review cleanup: candidate</span>
</div>

<div class="ladders">
  <figure>
    <h2>Movies</h2>
    {ladder(MOVIES, "Movie rules")}
    <figcaption>One finding per movie across the HD and 4K Radarr instances. A candidate gets the <code>deletion</code> tag in Radarr on the next <code>jft mark</code>; the owner deletes in Radarr.</figcaption>
  </figure>
  <figure>
    <h2>Seasons</h2>
    {ladder(SEASONS, "Season rules")}
    <figcaption>One finding per season, but the verdict is the show's: rungs 2 to 4 hold every season of the show, and rungs 5 and 6 draw the line at the earliest season anyone is watching. A candidate season is unmonitored in Sonarr and its series tagged <code>deletion</code> on <code>jft mark --kind seasons</code>; series tagged transcoded or needtranscode, and series unmonitored as a whole, are never touched.</figcaption>
  </figure>
</div>

<div class="tables">
  <section>
    <h2>The knobs, with today's values</h2>
    <div class="wrap">{table(KNOBS, ["Key", "Value", "Applies to", "What it does"])}</div>
    <p class="note">Every row is a one-line edit in <code>policy.yaml</code>; <code>jft report</code> and <code>jft report --kind seasons</code> show the effect without touching a server. What needs code rather than a knob: the order of the rungs, the frontier logic itself, undated plays counting as watching, and a delete override for seasons a keep tag protects.</p>
  </section>
  <section>
    <h2>Flags: shown on a finding, never change the verdict</h2>
    <div class="flags">
      <div><h3>Movies</h3><ul class="flaglist">{flags(FLAGS_M)}</ul></div>
      <div><h3>Seasons</h3><ul class="flaglist">{flags(FLAGS_S)}</ul></div>
    </div>
  </section>
</div>
</main>
</body>
</html>
"""

OUT.write_text(page, encoding="utf-8")
print("wrote", OUT, len(page), "bytes")
