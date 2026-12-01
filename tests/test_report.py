import csv
import io
import json
import re
from datetime import UTC, datetime, timedelta

from jft.config import Policy
from jft.facts import EvidenceContext, MovieFacts, RadarrFact, SourceFact, UserStateFact
from jft.report import (
    COLUMNS,
    listing_lines,
    scrub_users,
    sort_findings,
    summary_lines,
    to_csv,
    to_json,
)
from jft.rules import Category, evaluate

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
OLD = datetime(2023, 6, 14, tzinfo=UTC)


def ctx() -> EvidenceContext:
    return EvidenceContext(
        eval_time=NOW,
        scan_id=7,
        scan_status="complete",
        scan_fetched_at=NOW - timedelta(hours=2),
        in_scope_users=["u1", "u2"],
    )


def finding(item_id: str, title: str, size_gib: float, last_played: datetime | None, **extra):
    states = []
    if last_played:
        states = [
            UserStateFact(
                user_id="u1",
                user_name="alice",
                played=True,
                play_count=1,
                is_favorite=False,
                resume_ticks=0,
                last_played_at=last_played,
                observed_scan_id=7,
            )
        ]
    facts = MovieFacts(
        jellyfin_item_id=item_id,
        title=title,
        year=2001,
        date_created=OLD,
        first_seen_at=OLD,
        missing_since=None,
        library_names=["Movies"],
        sources=[
            SourceFact(path=f"/m/{item_id}.mkv", size_bytes=int(size_gib * 1024**3), height=1080)
        ],
        states=states,
        users_checked=["u1", "u2"],
        users_failed=[],
        exclusions=[],
        radarr=[
            RadarrFact(
                instance="hd",
                has_file=True,
                file_added_at=OLD,
                added_at=OLD,
                file_size=1,
                resolution=1080,
                matched_by=extra.get("matched_by", "tmdb"),
                tags=[],
                popularity=extra.get("popularity"),
                tmdb_votes=extra.get("votes"),
            )
        ],
    )
    return evaluate(facts, ctx(), Policy(policy_version=1))


def test_sort_by_activity_puts_never_played_first_then_oldest_then_largest():
    a = finding("a", "A", 1, OLD + timedelta(days=10))
    b = finding("b", "B", 5, None)
    c = finding("c", "C", 9, None)
    d = finding("d", "D", 2, OLD)
    assert [f.title for f in sort_findings([a, b, c, d])] == ["C", "B", "D", "A"]
    assert [f.title for f in sort_findings([a, b, c, d], "size")] == ["C", "B", "D", "A"][:1] + [
        "B",
        "D",
        "A",
    ]


def test_scrub_users_removes_the_name_from_the_sentence():
    f = finding("a", "A", 1, OLD)
    assert "by alice" in f.explanation
    s = scrub_users(f)
    assert (
        s.latest_activity_user is None
        and "by a user" in s.explanation
        and "alice" not in s.explanation
    )
    assert f.latest_activity_user == "alice"  # the original is untouched


def test_csv_has_every_column_and_no_names_by_default():
    text = to_csv([finding("a", "A", 1.5, OLD)])
    rows = list(csv.DictReader(io.StringIO(text)))
    assert list(rows[0].keys()) == COLUMNS
    assert rows[0]["category"] == "review_cleanup" and rows[0]["size_gib"] == "1.5"
    assert rows[0]["latest_activity_user"] == "" and "alice" not in text
    assert "alice" in to_csv([finding("a", "A", 1.5, OLD)], include_users=True)


def test_json_carries_context_and_the_size_caveat():
    doc = json.loads(to_json(ctx(), Policy(policy_version=1), [finding("a", "A", 1, None)]))
    assert doc["scan_id"] == 7 and doc["users_in_scope"] == 2
    assert "immediate pool reclaim: unknown" in doc["size_note"]
    assert doc["findings"][0]["category"] == "never_played"
    assert doc["findings"][0]["cutoff"].startswith("2026-05-03")


def test_summary_counts_sizes_and_lists_id_mismatches():
    lines = summary_lines(
        ctx(),
        Policy(policy_version=1),
        [finding("a", "Alpha", 2, None, matched_by="filename"), finding("b", "Beta", 3, OLD)],
    )
    text = "\n".join(lines)
    assert re.search(r"^never_played\s+1\s+2\.0$", text, re.M)
    assert re.search(r"^review_cleanup\s+1\s+3\.0$", text, re.M)
    assert "Immediate pool reclaim: unknown" in text
    assert "Fix in Jellyfin (1)" in text and "- Alpha (2001)" in text


def test_listing_shows_votes_and_scrubs_names():
    f = finding("a", "A", 1, OLD, votes=120)
    lines = listing_lines([f], include_users=False, limit=5)
    assert lines[0] == "- A (2001)  [tmdb 120 votes]"
    assert "by a user" in lines[1]
    assert "alice" in listing_lines([f], include_users=True, limit=5)[1]


def test_listing_respects_limit():
    fs = [finding(str(i), f"T{i}", 1, None) for i in range(5)]
    assert len(listing_lines(fs, False, 2)) == 4


def test_categories_cover_every_finding():
    fs = [finding("a", "A", 1, None), finding("b", "B", 1, OLD)]
    assert {f.category for f in fs} == {Category.NEVER_PLAYED, Category.REVIEW_CLEANUP}
