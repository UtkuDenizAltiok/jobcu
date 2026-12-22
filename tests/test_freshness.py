from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from jobcu.freshness import (
    day_at,
    day_at_utc,
    days_back,
    earliest_possible,
    freshness,
    latest_possible,
    parse_iso,
    window_start,
)

NOW = datetime(2026, 9, 17, 12, 0, tzinfo=UTC)


def test_exact_times_are_compared_directly():
    start = window_start(NOW, 6)
    assert freshness(NOW - timedelta(hours=5), "exact", start) == "fresh"
    assert freshness(NOW - timedelta(hours=7), "exact", start) == "too_old"


def test_a_day_is_too_old_only_when_the_whole_day_is_before_the_window():
    start = window_start(NOW, 24)
    two_days_ago = day_at_utc((NOW - timedelta(days=2)).date())
    yesterday = day_at_utc((NOW - timedelta(days=1)).date())
    assert freshness(two_days_ago, "day", start) == "too_old"
    assert freshness(yesterday, "day", start) == "fresh"
    # "Today" can't be proven older than 6 hours, so it isn't hidden.
    assert freshness(day_at_utc(NOW.date()), "day", window_start(NOW, 6)) == "fresh"


def test_unknown_dates_stay_unknown():
    assert freshness(None, "unknown", window_start(NOW, 24)) == "unknown"


def test_whole_days_cover_the_window():
    assert [days_back(h) for h in (6, 24, 48, 72, 168)] == [1, 1, 2, 3, 7]


def test_a_48_hour_window_keeps_two_days_of_ads_and_drops_older_ones():
    start = window_start(NOW, 48)
    assert freshness(NOW - timedelta(hours=47), "exact", start) == "fresh"
    assert freshness(NOW - timedelta(hours=49), "exact", start) == "too_old"
    assert freshness(day_at_utc((NOW - timedelta(days=2)).date()), "day", start) == "fresh"
    assert freshness(day_at_utc((NOW - timedelta(days=3)).date()), "day", start) == "too_old"


def test_iso_dates_are_read_with_time_zones():
    assert parse_iso("2026-09-17T13:32:59Z") == datetime(2026, 9, 17, 13, 32, 59, tzinfo=UTC)
    assert parse_iso("2026-09-17T13:32:59").tzinfo is not None
    assert parse_iso("not a date") is None


BERLIN = ZoneInfo("Europe/Berlin")
# A 24-hour search started at 00:09 in Germany (8 Dec 2026, 23:09 UTC the day before).
JUST_AFTER_MIDNIGHT = datetime(2026, 12, 7, 23, 9, tzinfo=UTC)


def test_a_day_from_a_source_in_a_known_zone_counts_as_that_day_there():
    # The window began at 00:09 on 7 Dec in Germany: the job agency's 6 Dec ended before it.
    start = window_start(JUST_AFTER_MIDNIGHT, 24)
    assert freshness(day_at(date(2026, 12, 6), BERLIN), "day", start) == "too_old"
    assert freshness(day_at(date(2026, 12, 7), BERLIN), "day", start) == "fresh"
    # A day whose zone is unknown could still be a day further west: it isn't hidden.
    assert freshness(day_at_utc(date(2026, 12, 6)), "day", start) == "fresh"


def test_a_day_in_a_known_zone_reads_back_the_same_after_saving():
    posted = day_at(date(2026, 12, 6), BERLIN)
    saved = parse_iso(posted.isoformat())
    assert saved.isoformat() == "2026-12-06T12:00:00+01:00"
    # The page reads a day from its UTC date: still 6 December.
    assert saved.astimezone(UTC).date() == date(2026, 12, 6)
    start = window_start(JUST_AFTER_MIDNIGHT, 24)
    assert freshness(saved, "day", start) == freshness(posted, "day", start) == "too_old"


def test_a_day_when_clocks_change_is_never_cut_short():
    # 25 Oct 2026: German clocks go back at 3:00. The day ran from 22:00 UTC on 24 Oct (summer
    # time) to 23:00 UTC on 25 Oct (winter time).
    back = day_at(date(2026, 10, 25), BERLIN)
    assert earliest_possible(back, "day") <= datetime(2026, 10, 24, 22, 0, tzinfo=UTC)
    assert latest_possible(back, "day") == datetime(2026, 10, 25, 23, 0, tzinfo=UTC)
    # 29 Mar 2026: clocks go forward at 2:00; the day ended at 22:00 UTC (summer time).
    forward = day_at(date(2026, 3, 29), BERLIN)
    assert earliest_possible(forward, "day") <= datetime(2026, 3, 28, 23, 0, tzinfo=UTC)
    assert latest_possible(forward, "day") == datetime(2026, 3, 29, 22, 0, tzinfo=UTC)


def test_a_day_in_a_zone_at_utc_is_never_hidden_early():
    # In winter the UK's offset is zero, the same as a day of unknown zone: the margin stays.
    london = day_at(date(2026, 12, 6), ZoneInfo("Europe/London"))
    assert london.utcoffset() == timedelta(0)
    assert latest_possible(london, "day") >= datetime(2026, 12, 7, 0, 0, tzinfo=UTC)


def test_national_job_services_give_days_in_their_own_time_zone():
    from jobcu.sources import (
        bundesagentur,
        jobsacuk,
        leforem,
        nav,
        reed,
        servicebund,
        teachingvacancies,
        werkenvoornederland,
    )

    agency = bundesagentur.to_found_job({"referenznummer": "10001-1", "stellenangebotsTitel": "X",
                                         "datumErsteVeroeffentlichung": "2026-12-06"})
    assert agency.posted_at.isoformat() == "2026-12-06T12:00:00+01:00"
    assert servicebund._posted("Sun, 06 Dec 2026 00:00:00 +0100")[0].isoformat() == (
        "2026-12-06T12:00:00+01:00")
    assert nav._norwegian_day("2026-12-06T00:00:00+01:00")[0].isoformat() == (
        "2026-12-06T12:00:00+01:00")
    forem = leforem.to_found_job({"numerooffreforem": "1", "titreoffre": "X",
                                  "datedebutdiffusion": "2026-12-06"})
    assert forem.posted_at.isoformat() == "2026-12-06T12:00:00+01:00"
    page = ('<html><head><script type="application/ld+json">{"@type": "JobPosting", "title": "X",'
            ' "datePosted": "2026-12-06", "description": "The ad."}</script></head>'
            "<body><p>The ad.</p></body></html>")
    dutch = werkenvoornederland.from_page(
        "https://www.werkenvoornederland.nl/vacatures/engineer-ABC-2026-123", "X", page)
    assert dutch.posted_at.isoformat() == "2026-12-06T12:00:00+01:00"
    # UK days: offset zero in winter (the margin stays), an hour in summer.
    assert reed._parse_day("06/07/2026").isoformat() == "2026-07-06T12:00:00+01:00"
    school = teachingvacancies.to_found_job({"url": "https://example.org/jobs/1", "title": "X",
                                             "datePosted": "2026-07-06"})
    assert school.posted_at.isoformat() == "2026-07-06T12:00:00+01:00"
    listing = ('<div class="j-search-result__result" data-advert-id="7"><a href="/job/7">X</a>'
               "<div><strong>Date Placed</strong>: 6 Jul</div></div>")
    [academic] = jobsacuk.parse_results(listing, date(2026, 7, 8))
    assert academic.posted_at.isoformat() == "2026-07-06T12:00:00+01:00"
