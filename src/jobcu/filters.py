"""The free rules filter: objective facts only, no AI.

A job is left out only when a fact proves it doesn't fit:
- it was marked Not interested before
- it's proven older than "Posted within": by its earliest copy's date, or because Jobcu
  already showed it in a search before that time began (a job posted again looks new). A
  source that lists ads days after their date (JSearch) doesn't prove that within its lag:
  the job is new to this search unless Jobcu showed it before. One exception: a job Jobcu has
  never shown, which the employer's own career site lists from before the window while
  another copy is dated inside it, was posted again and is still open; it stays, and its card
  says when the employer first posted it (`first_posted_by_employer`).
- its closing date for applications has passed
- the source states a job type the user didn't tick
- the source states it's fully remote and remote jobs are excluded
- the source states a country outside the countries searched
- a location condition the AI checked says this place doesn't fit (for example a town that is
  too small, one the person asked to avoid, or too far from the places a condition measures
  to). A job whose place can't be recognised is kept and shown as "not checked" on its card.

Every left-out job is counted with its reason, for "Search details".
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from jobcu import applications, travel, vacancy_evidence
from jobcu.dedupe import JobGroup
from jobcu.freshness import earliest_possible, freshness, window_start
from jobcu.jobstore import JobState
from jobcu.location import fits
from jobcu.placenames import names_an_office

# A job an employer posted before the window and a job board re-listed recently stays (when never
# shown before) only up to this age; older re-listed ads are treated as too old.
MAX_RELISTED_AGE = timedelta(days=30)

REASONS = {
    **vacancy_evidence.REASONS,
    "dismissed": "Marked Not interested before",
    "location_condition": "The place doesn't fit a condition you wrote",
    "too_old": "Older than your \"Posted within\" choice",
    "repost": "Posted again: Jobcu saw it before your \"Posted within\" time",
    "shown_before": "Shown in an earlier search already",
    "closed": "The closing date for applications has passed",
    "job_type": "A job type you didn't tick",
    "remote": "Fully remote (you excluded remote jobs)",
    "country": "In a country you didn't search",
    "application_route": applications.EXCLUSION_REASON,
    "reported_application_route": applications.REPORTED_EXCLUSION_REASON,
}


@dataclass
class FilterOutcome:
    kept: list[int] = field(default_factory=list)  # indexes into the groups
    left_out: Counter = field(default_factory=Counter)
    # Which jobs each reason left out, so the screen can show them if it wants to.
    by_reason: dict[str, list[int]] = field(default_factory=dict)
    # Jobs left out only because Jobcu showed them before the window began, now dated inside it:
    # the search may assess them again as reposted (search._reposts_to_assess).
    reposted: list[int] = field(default_factory=list)


def apply_rules(
    groups: list[JobGroup],
    remembered_states: list[JobState | None],
    *,
    started_at: datetime,
    posted_within_hours: int,
    job_types: list[str],
    exclude_remote: bool,
    countries: list[str],
    conditions: list | None = None,
    first_shown: list[datetime | None] | None = None,
    last_shown: list[datetime | None] | None = None,
) -> FilterOutcome:
    """`first_shown` and `last_shown` say when Jobcu first and most recently listed each job with
    its score and a checked place, if ever (jobstore.first_assessed / jobstore.last_assessed)."""
    outcome = FilterOutcome()
    start = window_start(started_at, posted_within_hours)
    wanted_types = set(job_types)
    reported = applications.reported_urls()
    original = vacancy_evidence.group_reasons(groups, start)
    for index, group in enumerate(groups):
        args = (group, remembered_states[index], start, wanted_types, exclude_remote,
                set(countries), conditions or [], started_at)
        first = first_shown[index] if first_shown else None
        recent = last_shown[index] if last_shown else first
        reason = original.get(index) or _reason(*args, first, reported, last_shown=recent)
        if (reason == "repost" and index not in original
                and freshness(group.posted_at, group.date_precision, start) == "fresh"
                and _reason(*args, None, reported) is None):
            outcome.reposted.append(index)
        if reason:
            outcome.left_out[reason] += 1
            outcome.by_reason.setdefault(reason, []).append(index)
        else:
            outcome.kept.append(index)
    return outcome


def employer_reposted(group: JobGroup, recent: datetime | None, now: datetime) -> bool:
    """A later employer publication can establish a new posting even a day after a search.
    The oldest dated copy must also be newer. Board refreshes and partial days cannot prove it.
    """
    if recent is None:
        return False
    first = earliest_possible(group.posted_at, group.date_precision)
    return bool(first and recent < first <= now and any(
        group.source_kinds.get(copy.source) == "employer"
        and (when := earliest_possible(copy.posted_at, copy.date_precision)) is not None
        and recent < when <= now for copy in group.copies))


def _reason(group, state, start, wanted_types, exclude_remote, countries, conditions,
            now, shown=None, reported=None, *, last_shown=None) -> str | None:
    if state is not None and state.dismissed:
        return "dismissed"
    if route := applications.exclusion_key(group, reported):
        return route
    # "Posted within 24 hours" means what it says, also for sites that list ads days late
    # (JSearch, FreeHire): their late ads were 55 of search 16's 186 cards, and the person asked
    # for nothing older than the window (2026-11-04).
    if freshness(group.posted_at, group.date_precision, start) == "too_old":
        first_posted = first_posted_by_employer(group, start)
        if not (shown is None and first_posted is not None
                and not relist_too_old(first_posted, now)):
            return "repost" if any(copy.older_copy for copy in group.copies) else "too_old"
    # Shown again inside this window (including a repost already shown by yesterday's search):
    # it isn't new to the person, whatever its date or original first-seen date says.
    recent = last_shown if last_shown is not None else shown
    if shown is not None and employer_reposted(group, recent, now):
        return "repost"
    if recent is not None and start <= recent < now:
        return "shown_before"
    # Shown in an earlier search before the window began: the job existed then, whatever date
    # its ads give now (45 of search 11's 349 cards, most re-dated by Adzuna).
    if shown is not None and shown < start:
        return "repost"
    # Shown by an earlier search inside this window: it isn't new to the person, whatever its
    # date says (search 16 showed 60 of search 15's cards again). A date later than that showing
    # is the same job dated again, not a new one: search 17 began 50 minutes earlier in the day
    # than search 16 and showed 5 of its cards again, one dated 19:34 that search 16 had shown at
    # 21:46, and one that a job site dated again 2.5 hours after search 16 showed it.
    if shown is not None and shown < now:
        return "shown_before"
    if group.closes_at is not None and group.closes_at < now:
        return "closed"
    # Left out only if the employer's own career system says it's a type not ticked. A job site's
    # tag alone can be wrong (three of hackajob's £37,000-85,000 engineering roles, and an ad asking
    # for at least 35 hours a week, were "part-time"): the ad text decides those after scoring
    # (search._ad_exclusion).
    if leaves_for_job_type(group, None, wanted_types):
        return "job_type"
    if exclude_remote and fully_remote(group):
        return "remote"
    stated_countries = {c.country for c in group.copies if c.country}
    if stated_countries and not (stated_countries & countries):
        return "country"
    if fails_a_condition(group, conditions):
        return "location_condition"
    return None


def relist_too_old(first_posted: datetime | None, now: datetime) -> bool:
    """True when an employer's original posting date is older than MAX_RELISTED_AGE."""
    return first_posted is not None and (now - first_posted) > MAX_RELISTED_AGE


def first_posted_by_employer(group: JobGroup, start: datetime, *,
                             online_date: datetime | None = None) -> datetime | None:
    """When the employer first posted a job that was posted again inside the window: its own
    career site (or verified online posting date) lists it from before `start`, and another copy
    (a job site's, or the employer's listing made again) is dated inside it. None otherwise.

    The employer's list is read today, so the job is still open. Never-seen re-listed jobs stay
    up to MAX_RELISTED_AGE (30 days) with the employer's original posting date shown clearly;
    anything older than 30 days or already shown earlier leaves (`_reason`)."""
    fresh = any(freshness(copy.posted_at, copy.date_precision, start) == "fresh"
                for copy in group.copies)
    older = [copy.posted_at for copy in group.copies
             if group.source_kinds.get(copy.source) == "employer" and copy.posted_at
             and freshness(copy.posted_at, copy.date_precision, start) == "too_old"]
    if online_date is not None and freshness(online_date, "day", start) == "too_old":
        older.append(online_date)
    return min(older) if fresh and older else None


def job_types_of(group: JobGroup, scored: dict | None) -> list[str]:
    """The job's types: what its job sites say, unless they leave it open between several
    ("contract" on Adzuna can be fixed-term, freelance or part-time) and the ad text says which
    one it is. When no site says, the ad text decides alone."""
    stated = sorted({t for c in group.copies for t in c.job_types})
    read = (scored or {}).get("job_type")
    # These two hints describe a full-time schedule with an unspecified contract. Student work
    # and freelance or contract work can also be full-time; the ad may refine this broad
    # schedule (search 22: "project-based work (2-4 months)" tagged so, shown at 78).
    schedule_only = (read in ("internship_or_working_student", "freelance_or_contract")
                     and set(stated) == {"full_time_permanent", "fixed_term"})
    if read and read != "unclear" and (
            not stated or (len(stated) > 1 and (read in stated or schedule_only))):
        return [read]
    return stated


def leaves_for_job_type(group: JobGroup, scored: dict | None, wanted: set[str] | list[str]) -> bool:
    """Whether the job is proven to be of types the person didn't tick: its types
    (job_types_of) aren't ticked and come from the ad text (the score's reading) or the
    employer's own career system. A job site's tag alone can keep a job, never remove it, and an
    ad text that names a ticked type keeps it too."""
    wanted = set(wanted)
    types = job_types_of(group, scored)
    read = (scored or {}).get("job_type")
    if not types or set(types) & wanted or read in wanted:
        return False
    from_ad = bool(read) and read != "unclear" and types == [read]
    from_employer = any(c.job_types and group.source_kinds.get(c.source) == "employer"
                        for c in group.copies)
    return from_ad or from_employer


def fully_remote(group: JobGroup) -> bool:
    """Certainly done fully remotely: every copy that says how the job is done says remote, and no
    copy names an office among its places. Samsara's "London - UK2; Remote - UK" and Wayve's three
    offices plus "Remote, Germany" offer an office, so the ad text decides those after scoring."""
    stating = [c for c in group.copies if c.work_mode]
    return (bool(stating) and all(c.work_mode == "remote" for c in stating)
            and not any(names_an_office(c.location_text) for c in group.copies))


def fails_a_condition(group: JobGroup, conditions: list) -> bool:
    """True when a condition the person wrote about places says this job's place doesn't fit."""
    return any(condition_fit(condition, group) == "no" for condition in conditions)


def fails_named_places(group: JobGroup, plan) -> bool:
    """True when named city places in `plan.places` (with no active `near` condition covering
    that country) prove every resolved workplace of the job is outside the wanted cities.

    Sources keep bare-country, reachable-region and multi-workplace ads so their full text can
    reveal the real town; once every workplace is placed, this checks them against the named
    cities too.
    """
    from jobcu import places as place_list
    from jobcu.sources.matching import DEFAULT_RADIUS_KM

    country = travel.job_country(group)
    if not country or not plan.places:
        return False
    country_places = [p for p in plan.places if p.country == country]
    if not country_places or any(p.kind != "city" for p in country_places):
        return False
    if any(c.filters and c.kind == "near" and (not c.countries or country in c.countries)
           for c in plan.conditions):
        return False
    if travel.workplace_conflict(group):
        return False
    found = travel.found_places(group)
    if not found and any(
            place_list.names_more_places(copy.location_text) for copy in group.copies):
        return False
    if any(place_list.locate(name, country) is None for name in found):
        return False
    wanted_cities: list[tuple[place_list.Town, float]] = []
    for place in country_places:
        town = (place_list.find(place.local_name, country)
                or place_list.find(place.name, country))
        if town is None:
            return False  # an unrecognised wanted city cannot safely rule jobs out
        wanted_cities.append((town, place.radius_km or DEFAULT_RADIUS_KM))
    sites = travel.job_sites(group)
    points = [travel.job_point(site) for site in sites]
    if not points or any(point is None for point in points):
        return False
    return not any(
        place_list.distance_km(city, point) <= radius
        for point in points if point is not None
        for city, radius in wanted_cities
    )


def condition_fit(condition, group: JobGroup) -> str:
    """"yes", "no" or "unknown" for a job and one of the conditions the person wrote. A job with
    several workplaces fits when one of them does (travel.job_sites)."""
    if condition.kind != "about_job" and (sites := travel.job_sites(group))[0] is not group:
        if condition.kind == "near":
            return travel.answer(condition, group)
        return travel.combined([condition_fit(condition, site) for site in sites])
    if condition.kind != "about_job" and travel.workplace_conflict(group):
        return "unknown"
    if condition.kind == "near":
        return travel.answer(condition, group)
    country = next((c.country for c in group.copies if c.country), None)
    answers = {fits(condition, country, place) for place in travel.job_places(group)}
    if "yes" in answers:
        return "yes"
    return "no" if "no" in answers else "unknown"
