"""Free monthly web searches: counted in the provider's month, shared fairly over the days."""

from datetime import UTC, datetime

import pytest

from jobcu import db
from jobcu.ai.base import AILimitReached, Usage
from jobcu.ai.client import AIClient
from jobcu.ai.usage import UsageLog, billing_days_left, billing_month_start
from jobcu.search import free_web_search_share
from jobcu.settings import Settings


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize("now,start,days", [
    # Google's month is Pacific time: 10:00 in Turkey on the 1st is still the old month at 06:59Z.
    ("2026-11-01T06:59:00", "2026-10-01T07:00:00", 1),
    ("2026-11-01T07:00:00", "2026-11-01T07:00:00", 30),
    ("2026-12-15T12:00:00", "2026-12-01T08:00:00", 17),  # winter time: UTC-8
])
def test_the_month_follows_pacific_time(now, start, days):
    assert billing_month_start(at(now)) == at(start)
    assert billing_days_left(at(now)) == days


def record(provider, created_at, searches, results=0):
    UsageLog().record(step="job_places", provider=provider, model="fictional-model",
                      usage=Usage(10, 5, web_searches=searches, web_results=results),
                      created_at=created_at)


def test_every_billed_search_at_the_provider_this_month_counts():
    record("gemini", "2026-11-01T06:00:00.000Z", 40)  # still October in Pacific time
    record("gemini", "2026-11-02T09:00:00.000Z", 7)
    record("gemini", "2026-11-03T09:00:00.000Z", 2, results=1)
    record("anthropic", "2026-11-03T09:00:00.000Z", 50)
    assert UsageLog().web_searches_this_month("gemini", at("2026-11-04T00:00:00")) == 10


def failed(provider, created_at, searches, search_id=None):
    """A request that ended without a usage report: the provider failed it, or it was
    cancelled. Only the searches seen until then are known."""
    UsageLog().record(step="job_places", provider=provider, model="fictional-model",
                      usage=Usage(web_searches=searches, unreported_requests=1),
                      created_at=created_at, search_id=search_id)


def test_searches_inside_a_request_google_failed_or_that_was_cancelled_are_not_counted():
    # Google's billing report, November 2026: on three search days its token counts equalled the
    # finished requests' exactly and its search queries were theirs within 5%; the requests it
    # failed and the ones a stopped search cancelled were not billed. Counting them took about a
    # quarter of a search's share of the free searches away.
    record("gemini", "2026-11-02T09:00:00.000Z", 7)
    failed("gemini", "2026-11-02T09:01:00.000Z", 30)
    assert UsageLog().web_searches_this_month("gemini", at("2026-11-04T00:00:00")) == 7
    # A request whose tokens were reported did finish: its searches are billed, also when
    # part of its usage is missing.
    UsageLog().record(step="job_places", provider="gemini", model="fictional-model",
                      usage=Usage(10, 5, web_searches=1, unreported_requests=1),
                      created_at="2026-11-02T09:02:00.000Z")
    assert UsageLog().web_searches_this_month("gemini", at("2026-11-04T00:00:00")) == 8
    # Nothing measured says another provider leaves such searches unbilled: they still count.
    failed("anthropic", "2026-11-02T09:01:00.000Z", 30)
    assert UsageLog().web_searches_this_month("anthropic", at("2026-11-04T00:00:00")) == 30


def test_a_continued_search_starts_from_the_searches_it_was_billed_for():
    with db.connect() as conn:
        search_id = conn.execute("INSERT INTO searches (started_at, status, form_json) "
                                 "VALUES ('2026-11-02T09:00:00.000Z', 'stopped', '{}')").lastrowid
    UsageLog().record(step="job_places", provider="gemini", model="fictional-model",
                      usage=Usage(10, 5, web_searches=6), search_id=search_id)
    UsageLog().record(step="employers", provider="gemini", model="fictional-model",
                      usage=Usage(10, 5, web_searches=20), search_id=search_id)  # own allowance
    failed("gemini", "2026-11-02T09:01:00.000Z", 30, search_id=search_id)
    settings = settings_with(None)
    settings.limits.web_search_cap = 50
    client = AIClient(settings, adapter=Searcher(), usage_log=UsageLog(), search_id=search_id)
    assert client.web_searches_used == 6 and client.web_searches_left() == 44


def settings_with(free, provider="gemini", research=None):
    settings = Settings()
    settings.ai.provider, settings.ai.model = provider, "fictional-model"
    settings.ai.research_provider = research
    settings.limits.free_web_searches = free
    return settings


def test_each_search_gets_a_fair_share_of_what_is_left():
    now = at("2026-11-21T12:00:00")  # ten days left, today included
    record("gemini", "2026-11-05T09:00:00.000Z", 4000)
    with db.connect() as conn:  # this person searches twice a day
        conn.executemany("INSERT INTO searches (started_at, status, form_json) VALUES (?, ?, ?)",
                         [("2026-11-15T09:00:00.000Z", "finished", "{}")] * 28)
    # 4,850 usable (3% kept back), 850 left over 9.8 days at two searches a day (Pacific month
    # ends 1 Dec 08:00 UTC).
    assert free_web_search_share(settings_with(5000), now) == 44
    assert free_web_search_share(settings_with(4000), now) == 0
    assert free_web_search_share(settings_with(None), now) is None
    # The research provider's own searches count, not the main provider's.
    assert free_web_search_share(settings_with(5000, "openrouter", "gemini"), now) == 44
    assert free_web_search_share(settings_with(5000, "openrouter", "anthropic"), now) == 247


def test_a_planned_month_divides_the_free_searches_equally_by_search_days():
    from jobcu.settings import save_settings

    now = at("2026-11-21T12:00:00")
    record("gemini", "2026-11-05T09:00:00.000Z", 2000)
    planned = settings_with(5000)
    planned.limits.searches_per_month = 24  # the owner's plan: 24 searches of one day each
    save_settings(planned)
    with db.connect() as conn:  # ten daily searches and one 72-hour one: 13 days covered
        conn.executemany("INSERT INTO searches (started_at, status, form_json) VALUES (?, ?, ?)",
                         [("2026-11-10T19:00:00.000Z", "finished",
                           '{"posted_within_hours": 24}')] * 10
                         + [("2026-11-14T19:00:00.000Z", "finished",
                             '{"posted_within_hours": 72}'),
                            ("2026-11-20T19:00:00.000Z", "stopped", "{}")])
    # 2,850 left of the 4,850 usable for the 11 planned search days still to come; a 48-hour
    # search takes two and a 72-hour search takes three.
    assert free_web_search_share(planned, now) == 260
    assert free_web_search_share(planned, now, hours=48) == 519
    assert free_web_search_share(planned, now, hours=72) == 778
    # A finished 48-hour search counts as two covered days of the planned month.
    with db.connect() as conn:
        conn.execute("INSERT INTO searches (started_at, status, form_json) VALUES (?, ?, ?)",
                     ("2026-11-18T19:00:00.000Z", "finished", '{"posted_within_hours": 48}'))
    assert free_web_search_share(planned, now) == 317  # 2,850 / 9 days left


class Searcher:
    can_search_the_web = True


def test_a_used_share_stops_research_with_its_own_reason():
    settings = settings_with(None)
    settings.limits.web_search_cap = 10
    client = AIClient(settings, adapter=Searcher(), free_web_search_share=0)
    assert client.web_searches_left() == 0 and client.free_share_reached()
    with pytest.raises(AILimitReached, match="share of this month's free web searches"):
        client.research(step="job_places", system="Fictional", prompt="Fictional")
    # The smaller per-search limit decides when it is the one reached.
    client = AIClient(settings, adapter=Searcher(), free_web_search_share=20)
    assert client.web_searches_left() == 10 and not client.free_share_reached()


def test_when_paid_limits_only_tell_the_free_share_still_holds_and_running_out_is_said():
    # 2026-11-07: with paid limits that only tell, a search used paid web searches unasked, about
    # three times its share of the free ones. The share now holds; past it the search asks.
    from jobcu.search import free_searches_note

    now = at("2026-11-21T12:00:00")
    told = settings_with(5000)
    told.limits.paid_limits = "tell"
    record("gemini", "2026-11-05T09:00:00.000Z", 4000)
    assert free_web_search_share(told, now) == free_web_search_share(settings_with(5000), now) > 0
    record("gemini", "2026-11-06T09:00:00.000Z", 1200)
    assert free_web_search_share(told, now) == 0  # used up: every further look-up is asked
    assert "5,000 free web searches are used up (5,200 so far)" in free_searches_note(told, now)
    assert free_searches_note(settings_with(5000), now) is None  # stopping: the share asks
    more = settings_with(6000)
    more.limits.paid_limits = "tell"
    assert free_searches_note(more, now) is None  # 800 free ones still left
