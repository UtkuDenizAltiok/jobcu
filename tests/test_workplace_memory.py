"""Known workplaces can settle new journeys without another web lookup."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_jobplace import Researcher, jobs, online

from jobcu import jobplace, travel, workplace_memory

NOW = datetime.now(UTC)


def test_the_same_vacancy_reuses_a_sourced_town_even_below_the_online_threshold():
    old, = jobs(("UK", "GB"))
    reader = Researcher(["J0 This job is in Bristol."],
                        [[{**online("J0", ["Bristol"]), "country": "GB"}]])
    jobplace.find_online(reader, [old], [0])
    new, = jobs(("UK", "GB"))
    assert new.place_from_web is None
    assert workplace_memory.recall([new], [0]) == 1
    assert travel.job_point(new).town == "Bristol"
    assert not jobplace.needs_looking_up(new)
    assert jobplace.MIN_SCORE == 50


@pytest.mark.parametrize(("key", "changed"), [
    ("source_job_id", "another"), ("company", "Example Foods"), ("title", "Baker"),
    ("location_text", "England"), ("country", "IE"), ("description", "A different location."),
])
def test_the_saved_workplace_does_not_transfer_to_a_different_vacancy(key, changed):
    old, = jobs(("UK", "GB"))
    workplace_memory.remember(old, ["Bristol"])
    new, = jobs(("UK", "GB"))
    setattr(new.main, key, changed)
    assert workplace_memory.recall([new], [0]) == 0
    assert new.place_from_web is None


def test_a_current_employer_location_or_conflict_overrides_old_evidence():
    group, = jobs(("UK", "GB"))
    workplace_memory.remember(group, ["Bristol"])
    group.copies.append(replace(group.main, location_text="Bath", source="employer"))
    group.source_kinds["employer"] = "employer"
    assert workplace_memory.recall([group], [0]) == 0
    workplace_memory.remember_employer(group)
    new, = jobs(("UK", "GB"))
    assert workplace_memory.recall([new], [0]) == 1
    assert new.place_from_web == ["Bath"]
    pending, = jobs(("UK", "GB"))
    pending.other_workplace = "Leeds"
    assert workplace_memory.recall([pending], [0]) == 0


def test_expired_evidence_and_conflicting_copies_leave_the_job_unplaced():
    first, second = jobs(("UK", "GB"), ("UK", "GB"))
    workplace_memory.remember(first, ["Bristol"], now=NOW)
    workplace_memory.remember(second, ["Leeds"], now=NOW)
    assert not workplace_memory.recall([first], [0], now=NOW + timedelta(days=31))
    first.copies.extend(second.copies)
    assert not workplace_memory.recall([first], [0], now=NOW + timedelta(days=1))


def test_a_job_with_several_workplaces_keeps_all_the_alternatives():
    group, = jobs(("UK", "GB"))
    workplace_memory.remember(group, ["London", "Leeds"])
    assert workplace_memory.recall([group], [0]) == 1
    assert {site.site for site in travel.job_sites(group)} == {"London", "Leeds"}


@pytest.mark.parametrize("notes", ["J0 No address. https://jobs.test/Bristol",
                                   "J0 No town.\nJ1 Bristol office"])
def test_a_town_from_a_link_or_another_ad_cannot_be_reused(notes):
    old, = jobs(("UK", "GB"))
    reader = Researcher([notes], [[{**online("J0", ["Bristol"]), "country": "GB"}]])
    jobplace.find_online(reader, [old], [0])
    new, = jobs(("UK", "GB"))
    assert workplace_memory.recall([new], [0]) == 0
