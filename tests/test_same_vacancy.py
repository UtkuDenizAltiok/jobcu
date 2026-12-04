"""Recruiters offering what may be one client's vacancy (pipeline.same_vacancy_posters), with
fictional ads."""

from datetime import UTC, datetime, timedelta

from jobcu import pipeline
from jobcu.dedupe import JobGroup
from jobcu.sources.base import FoundJob

TODAY = datetime.now(UTC).replace(hour=9)


def card(n, title, company, town="Hamburg", day=TODAY, text="Design power supplies.",
         country="DE"):
    job = FoundJob(source="board", source_job_id=str(n), url=f"https://jobs.example/{n}",
                   title=title, company=company, location_text=town, country=country,
                   posted_at=day, date_precision="day", description=text)
    return JobGroup([job], source_kinds={"board": "job_board"})


def notes(groups):
    return pipeline.same_vacancy_posters(groups, list(range(len(groups))))


def test_three_posters_of_one_title_in_one_town_on_one_day_are_told_of_each_other():
    groups = [card(1, "Entwicklungsingenieur Leistungselektronik (m/w/d)", "Alpha Technik GmbH"),
              card(2, "Entwicklungsingenieur (m/w/d) für Leistungselektronik", "Beta Engineering"),
              card(3, "Entwicklungsingenieur / Hardwareentwickler (m/w/d) Leistungselektronik",
                   "Gamma Personal GmbH"),
              card(4, "Konstrukteur (m/w/d) Antriebstechnik", "Alpha Technik GmbH")]
    found = notes(groups)
    assert found[0] == ["Beta Engineering", "Gamma Personal GmbH"]
    assert found[2] == ["Alpha Technik GmbH", "Beta Engineering"]
    assert 3 not in found  # another title


def test_two_posters_need_one_title_and_a_recruiter_among_them():
    # The ad says it is for a client of the poster's.
    for_a_client = "Für unseren Kunden, einen Hersteller in Hamburg, suchen wir dich."
    pair = [card(1, "Hardware Engineer (m/w/d)", "Delta GmbH", text=for_a_client),
            card(2, "Hardware Engineer", "Epsilon AG")]
    assert notes(pair) == {0: ["Epsilon AG"], 1: ["Delta GmbH"]}
    # A recruiter by its name.
    named = [card(1, "Nurse Practitioner", "Fictional Recruitment Ltd", town="London",
                  country="GB"),
             card(2, "Nurse Practitioner", "City Clinic", town="London", country="GB")]
    assert notes(named) == {0: ["City Clinic"], 1: ["Fictional Recruitment Ltd"]}
    # Two employers each posting their own vacancy: nothing to tell.
    own = [card(1, "Hardware Engineer", "Delta GmbH",
                text="We are recruiting a hardware engineer."),
           card(2, "Hardware Engineer", "Epsilon AG")]
    assert notes(own) == {}
    # Two posters of titles one within the other is not enough.
    near = [card(1, "Hardware Engineer Power", "Delta GmbH", text=for_a_client),
            card(2, "Hardware Engineer", "Epsilon AG")]
    assert notes(near) == {}


def test_other_towns_days_or_one_company_under_two_names_are_not_grouped():
    title = "Entwicklungsingenieur Leistungselektronik"
    assert notes([card(1, title, "Alpha GmbH"), card(2, title, "Beta GmbH", town="Berlin"),
                  card(3, title, "Gamma GmbH", day=TODAY - timedelta(days=1))]) == {}
    # A brand and its full name are one poster.
    assert notes([card(1, title, "Ultra"), card(2, title, "Ultra Electronics Systems"),
                  card(3, title, "Ultra Electronics Systems")]) == {}
    # A country alone names no town to compare.
    assert notes([card(1, title, "Alpha GmbH", town="Deutschland"),
                  card(2, title, "Beta GmbH", town="Deutschland"),
                  card(3, title, "Gamma GmbH", town="Deutschland")]) == {}
