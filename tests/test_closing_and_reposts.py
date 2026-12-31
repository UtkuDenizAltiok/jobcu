"""Closing dates for applications, and ads posted again."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from jobcu import db, jobstore
from jobcu.dedupe import group_duplicates
from jobcu.filters import REASONS, apply_rules, first_posted_by_employer
from jobcu.freshness import end_of_day, parse_closing
from jobcu.jobposting import find_job_posting
from jobcu.location import LocationPlan
from jobcu.pipeline import Collected, build_card, make_groups
from jobcu.settings import JOB_TYPES
from jobcu.sources.base import FoundJob

NOW = datetime(2026, 9, 24, 12, tzinfo=UTC)
class FakeSource:
    def __init__(self, kind):
        self.kind = kind


PLAN = LocationPlan(text="", understood_as="Anywhere.", countries=["DE"], places=[],
                    not_checked_yet=[], outside_supported_area=[], broad=True)


def found(job_id, **extra):
    base = dict(source="s", source_job_id=job_id, url=f"https://board.test/{job_id}",
                title=f"Sozialarbeiter {job_id}", company=f"Stadt {job_id}", country="DE",
                posted_at=NOW - timedelta(hours=2), date_precision="exact")
    return FoundJob(**{**base, **extra})


def test_a_passed_closing_date_leaves_the_job_out():
    jobs = [found("open", closes_at=NOW + timedelta(days=5)),
            found("closed", closes_at=NOW - timedelta(minutes=1)),
            found("unknown")]
    groups = group_duplicates(jobs, {"s": "job_board"})
    outcome = apply_rules(groups, [None] * len(groups), started_at=NOW, posted_within_hours=24,
                          job_types=list(JOB_TYPES), exclude_remote=False, countries=["DE"])
    assert {groups[i].main.source_job_id for i in outcome.kept} == {"open", "unknown"}
    assert dict(outcome.left_out) == {"closed": 1}
    assert "closing date" in REASONS["closed"]


def test_the_latest_closing_date_of_a_jobs_copies_counts():
    # The same job on two sites, one with an extended deadline: it's still open.
    first = found("1", title="Sozialarbeiter", company="Stadt Beispiel",
                  closes_at=NOW - timedelta(days=1))
    second = found("2", source="t", title="Sozialarbeiter", company="Stadt Beispiel",
                   closes_at=NOW + timedelta(days=3))
    groups = group_duplicates([first, second], {"s": "job_board", "t": "job_board"})
    assert len(groups) == 1 and groups[0].closes_at == NOW + timedelta(days=3)


def test_a_closing_day_lasts_until_its_end():
    berlin = ZoneInfo("Europe/Berlin")
    assert end_of_day(date(2026, 10, 7), berlin) == datetime(2026, 10, 7, 21, 59, tzinfo=UTC)
    assert parse_closing("2026-10-16") == datetime(2026, 10, 16, 23, 59, tzinfo=UTC)
    assert parse_closing("2026-10-16T23:59:00+01:00") == datetime(2026, 10, 16, 22, 59,
                                                                   tzinfo=UTC)
    assert parse_closing("") is None and parse_closing("soon") is None


def test_a_closing_date_at_midnight_means_the_whole_day():
    # Many sites write the closing day as midnight; the job stays open until that day ends.
    assert parse_closing("2026-12-01T00:00:00Z") == datetime(2026, 12, 1, 23, 59, tzinfo=UTC)
    assert parse_closing("2026-12-01T00:00:00+01:00") == datetime(2026, 12, 1, 22, 59, tzinfo=UTC)
    assert parse_closing("2026-12-01T09:00:00Z") == datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def test_the_standard_job_data_gives_the_closing_date():
    page = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "Teacher", '
            '"datePosted": "2026-09-24", "validThrough": "2026-10-16", '
            '"description": "Teach."}</script>')
    assert find_job_posting(page).valid_through == datetime(2026, 10, 16, 23, 59, tzinfo=UTC)


def card(job, first_seen_at=None):
    group = group_duplicates([job], {"s": "job_board"})[0]
    return build_card(group, job_id=1, is_new=False, state=None, scored=None, plan=PLAN,
                      source_names={"s": "Board"}, possible_duplicate_of=None, started_at=NOW,
                      posted_within_hours=24, first_seen_at=first_seen_at)


def test_cards_show_the_closing_date():
    closes = NOW + timedelta(days=5)
    assert card(found("1", closes_at=closes))["closes_at"] == closes.isoformat()
    assert card(found("2"))["closes_at"] is None


def test_a_job_seen_well_before_its_posting_date_is_marked_as_a_repost():
    job = found("1")  # the ad says two hours ago
    long_ago = NOW - timedelta(days=40)
    assert card(job, first_seen_at=long_ago)["first_seen_at"] == long_ago.isoformat()
    # Seen in this search, or since the ad was posted: nothing to say.
    assert card(job, first_seen_at=NOW)["first_seen_at"] is None
    assert card(job, first_seen_at=NOW - timedelta(hours=20))["first_seen_at"] is None
    assert card(job)["first_seen_at"] is None


def test_the_job_memory_says_when_a_job_was_first_shown():
    with db.connect() as conn:
        search_id = conn.execute(
            "INSERT INTO searches (status, form_json) VALUES ('running', '{}')").lastrowid
    group = group_duplicates([found("1")], {"s": "job_board"})[0]
    ids, _ = jobstore.remember([group], search_id)
    seen = jobstore.first_seen(ids)
    assert abs((seen[ids[0]] - datetime.now(UTC)).total_seconds()) < 60
    assert jobstore.first_seen([]) == {}


def rules(groups, first_shown=None, hours=72):
    return apply_rules(groups, [None] * len(groups), started_at=NOW, posted_within_hours=hours,
                       job_types=list(JOB_TYPES), exclude_remote=False, countries=["DE"],
                       first_shown=first_shown)


def test_a_job_shown_before_the_window_began_is_left_out_as_posted_again():
    # Search 11: Adzuna dated Redline's SMPS job 30 September; Jobcu had shown it on the 22nd.
    groups = group_duplicates([found("1"), found("2"), found("3")], {"s": "job_board"})
    outcome = rules(groups, first_shown=[NOW - timedelta(days=10), NOW - timedelta(hours=60),
                                         None])
    # Shown 60 hours ago, inside this 72-hour window: dated again since, but not new either.
    assert [groups[i].main.source_job_id for i in outcome.kept] == ["3"]
    assert dict(outcome.left_out) == {"repost": 1, "shown_before": 1}
    assert "Posted again" in REASONS["repost"]


def career_copy(job_id, days_old, older):
    return found(job_id, source="workday", title="Power Electronics Development Engineer",
                 company="GE Vernova", location_text="Berlin", older_copy=older,
                 posted_at=NOW - timedelta(days=days_old), date_precision="day")


def test_an_older_copy_on_the_employers_site_dates_the_same_job_elsewhere():
    # Search 11: "Posted 4 Days Ago" on GE Vernova's Workday site, dated yesterday on Adzuna.
    board = found("a1", source="adzuna", title="Power Electronics Development Engineer (m/w/d)",
                  company="GE Vernova", location_text="Berlin, Deutschland",
                  posted_at=NOW - timedelta(days=1))
    collected = Collected([board, career_copy("w1", 4, True)], [],
                          {"adzuna": FakeSource("aggregator"), "workday": FakeSource("employer")})
    assert collected.ads_found == 1
    groups = make_groups(collected)
    assert len(groups) == 1 and len(groups[0].copies) == 2
    # Shown by an earlier search: a repeat, whatever its dates.
    assert dict(rules(groups, first_shown=[NOW - timedelta(days=6)]).left_out) == {"repost": 1}


def employer_repost():
    board = found("a1", source="adzuna", title="Power Electronics Development Engineer (m/w/d)",
                  company="GE Vernova", location_text="Berlin, Deutschland",
                  posted_at=NOW - timedelta(days=1))
    collected = Collected([board, career_copy("w1", 20, True)], [],
                          {"adzuna": FakeSource("aggregator"), "workday": FakeSource("employer")})
    return make_groups(collected)


def test_a_job_never_shown_that_the_employer_posted_before_the_window_is_listed_as_a_repost():
    # Weeks-old graduate programmes that job sites listed again came in as new where Jobcu
    # didn't read the employer's older entries and were hidden where it did; the person had
    # never seen them and judged them among their best. The employer's list is read today, so
    # the job is still open: it stays, and says when the employer posted it.
    groups = employer_repost()
    assert first_posted_by_employer(groups[0], NOW - timedelta(hours=72)) == (
        groups[0].copies[1].posted_at)
    outcome = rules(groups)
    assert outcome.kept == [0] and not outcome.left_out
    shown = build_card(groups[0], job_id=1, is_new=True, state=None, scored=None, plan=PLAN,
                       source_names={"adzuna": "Adzuna", "workday": "Workday"},
                       possible_duplicate_of=None, started_at=NOW, posted_within_hours=72)
    # Dated the day it was posted again, so it isn't an old ad among the new ones; the
    # employer's own page is its main link, and it never carries a "New" badge.
    assert shown["posted_at"] == (NOW - timedelta(days=1)).isoformat() and shown["date_known"]
    assert shown["first_posted_at"] == (NOW - timedelta(days=20)).isoformat()
    assert shown["reposted"] and not shown["is_new"]
    assert shown["main_link"]["url"].startswith("https://board.test/w1")


def test_relisted_employer_postings_older_than_30_days_are_hidden():
    board = found("a1", source="adzuna", title="Ward Nurse", company="Northwind Health",
                  location_text="Berlin, Deutschland", posted_at=NOW - timedelta(hours=12))
    ancient = found("w1", source="workday", title="Ward Nurse", company="Northwind Health",
                    location_text="Berlin, Deutschland", posted_at=NOW - timedelta(days=45),
                    older_copy=True)
    collected = Collected([board, ancient], [],
                          {"adzuna": FakeSource("aggregator"), "workday": FakeSource("employer")})
    groups = make_groups(collected)
    assert len(groups) == 1
    assert dict(rules(groups).left_out) == {"repost": 1}


def test_verified_postings_filter_hides_stale_and_keeps_recent_reposts():
    from jobcu import pool, search

    fresh_copy = found("a1", source="adzuna", title="Ward Nurse", company="Northwind Health",
                       location_text="Berlin", posted_at=NOW - timedelta(hours=6))
    g_ancient = make_groups(Collected([fresh_copy], [], {"adzuna": FakeSource("aggregator")}))[0]
    g_keep = make_groups(Collected([found(
        "a2", source="adzuna", title="Clinic Chef", company="Example Kitchen",
        location_text="Berlin", posted_at=NOW - timedelta(hours=6))],
        [], {"adzuna": FakeSource("aggregator")}))[0]
    g_recent_repost = make_groups(Collected([found(
        "a3", source="adzuna", title="School Teacher", company="River Academy",
        location_text="Berlin", posted_at=NOW - timedelta(hours=6))],
        [], {"adzuna": FakeSource("aggregator")}))[0]
    g_old_repost = make_groups(Collected([found(
        "a4", source="adzuna", title="Lab Assistant", company="Meadow Clinic",
        location_text="Berlin", posted_at=NOW - timedelta(hours=6))],
        [], {"adzuna": FakeSource("aggregator")}))[0]

    job_pool = pool.Pool(
        search_id=50,
        jobs=[
            pool.PoolJob(g_ancient, first_posted_online=(NOW - timedelta(days=70)).isoformat()),
            pool.PoolJob(g_keep, first_posted_online=(NOW - timedelta(days=18)).isoformat()),
            pool.PoolJob(g_recent_repost,
                         reposted_first_seen=(NOW - timedelta(days=14)).isoformat(),
                         first_posted_online=(NOW - timedelta(days=14)).isoformat()),
            pool.PoolJob(g_old_repost,
                         reposted_first_seen=(NOW - timedelta(days=14)).isoformat(),
                         first_posted_online=(NOW - timedelta(days=45)).isoformat()),
        ],
        profile={},
    )
    dropped = search._filter_verified_postings(
        [j.group for j in job_pool.jobs], job_pool, [0, 1, 2, 3], NOW, 48)
    # > 30 days old leaves even if reposted; <= 30 days old stays (clearly labelled as reposted).
    assert dropped == {0: "too_old", 3: "too_old"}


def test_a_job_sites_older_copy_alone_still_proves_a_job_old():
    # Job sites list ads late and date them again: only the employer's own list says when the
    # employer posted a job.
    old = found("j1", source="jsearch", title="Hardware Engineer", company="Beispiel GmbH",
                older_copy=True, posted_at=NOW - timedelta(days=9))
    fresh = found("a1", source="adzuna", title="Hardware Engineer", company="Beispiel GmbH",
                  posted_at=NOW - timedelta(hours=5))
    groups = make_groups(Collected([old, fresh], [], {"jsearch": FakeSource("aggregator"),
                                                      "adzuna": FakeSource("aggregator")}))
    assert len(groups) == 1 and first_posted_by_employer(groups[0], NOW - timedelta(hours=72)) \
        is None
    assert dict(rules(groups).left_out) == {"repost": 1}


def test_older_copies_alone_are_no_job_and_never_count_against_their_own_site():
    alone = career_copy("w1", 9, True)
    # The same title on the same site, fresh: perhaps a second vacancy, so it stays new.
    second = career_copy("w2", 1, False)
    other = found("x", source="workday", title="Hardware Engineer", company="Other GmbH",
                  older_copy=True, posted_at=NOW - timedelta(days=9))
    collected = Collected([alone, second, other], [], {"workday": FakeSource("employer")})
    groups = make_groups(collected)
    assert [[c.source_job_id for c in g.copies] for g in groups] == [["w2"]]
    assert rules(groups).kept == [0]


def test_an_exact_source_id_still_proves_a_repost_when_one_copy_was_redated():
    old = career_copy("same-req", 9, True)
    redated = career_copy("same-req", 1, False)
    collected = Collected([old, redated], [], {"workday": FakeSource("employer")})
    (group,) = make_groups(collected)
    assert len(group.copies) == 2 and group.posted_at == old.posted_at
    # The employer published its own vacancy again: listed once, as a repost, unless shown.
    assert first_posted_by_employer(group, NOW - timedelta(hours=72)) == old.posted_at
    assert rules([group]).kept == [0]
    assert dict(rules([group], first_shown=[NOW - timedelta(days=8)]).left_out) == {"repost": 1}


def test_the_closing_date_survives_the_saved_pool_and_the_ad_memory():
    from jobcu import pool

    closes = NOW + timedelta(days=9)
    job = found("1", closes_at=closes, description="Ganze Anzeige.", description_is_complete=True,
                latitude=52.5, longitude=13.4)
    saved = pool.Pool(search_id=41, jobs=[pool.PoolJob(group_duplicates([job], {})[0])],
                      profile={})
    pool.save(saved)
    assert pool.load(41).jobs[0].group.copies[0].closes_at == closes
    # The full ad remembered for a few days keeps its closing date and the page's coordinates.
    jobstore.remember_ad(job)
    summary = found("1")
    again = jobstore.remembered_ad(summary)
    assert again.closes_at == closes and (again.latitude, again.longitude) == (52.5, 13.4)
