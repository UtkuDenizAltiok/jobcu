import pytest

from jobcu.ai.base import AIInvalidOutput, AILimitReached
from jobcu.countries import COUNTRIES, languages_for
from jobcu.keywords import SearchTerm, tidy_terms
from jobcu.location import (
    LocationInterpretation,
    LocationUnderstanding,
    Place,
    SortedAnchor,
    SortedCondition,
    SortedConditions,
    interpret_location,
    plan_from,
)


def understanding(**changes):
    base = {
        "understood_as": "Jobs in Munich.",
        "limits_countries": True,
        "countries": [],
        "places": [],
        "conditions_about_places": [],
        "conditions_about_the_job": [],
        "outside_supported_area": [],
    }
    return LocationUnderstanding.model_validate({**base, **changes})


def test_supported_countries_are_the_owners_30():
    from jobcu.countries import LANGUAGE_NAMES

    assert len(COUNTRIES) == 30
    assert {"IE", "GB", "DE", "PL", "PT", "RO", "GR", "HU", "HR", "SK", "EE", "LV", "LT"} <= set(
        COUNTRIES
    )
    assert not {"LI", "SM", "AD", "MC", "VA", "TR", "RU", "UA", "BG"} & set(COUNTRIES)
    assert all(lang in LANGUAGE_NAMES for c in COUNTRIES.values() for lang in c.ad_languages)


def test_named_places_limit_languages_to_what_is_spoken_there():
    zurich = Place(name="Zurich", local_name="Zürich", country="CH", kind="city",
                   radius_km=None, languages=["de"])
    assert languages_for(["CH"], [zurich]) == ["en", "de"]
    assert languages_for(["CH"]) == ["en", "de", "fr", "it"]
    # A language the country doesn't use for job ads is ignored, falling back to the country's.
    odd = Place(name="Geneva", local_name="Genève", country="CH", kind="city",
                radius_km=None, languages=["pl"])
    assert languages_for(["CH"], [odd]) == ["en", "de", "fr", "it"]
    assert languages_for(["IE", "DE"], [zurich]) == ["en", "de"]


def test_languages_start_with_english_without_repeats():
    assert languages_for(["DE", "AT", "CH", "IE"]) == ["en", "de", "fr", "it"]


def test_empty_location_searches_everywhere_without_asking_the_ai():
    class NoAI:
        def generate(self, *args, **kwargs):
            raise AssertionError("the AI should not be asked")

    plan = interpret_location(NoAI(), "   ")
    assert plan.broad and len(plan.countries) == len(COUNTRIES)


@pytest.mark.parametrize("text,countries,conditions", [
    ("Germany, Ireland or the UK, within 45 minutes of a city centre with 0.3% of its people",
     ["DE", "IE", "GB"], [SortedCondition(
         text="within 45 minutes of a city centre with 0.3% of its people",
         understood_as="45 minutes to a large city's centre", kind="near", max_minutes=45,
         travel_mode="transit", anchor=SortedAnchor(description="large cities",
                                                   min_share_of_country=0.003, to_centre=True))]),
    ("Nursing jobs in German towns with 50,000 people; visa sponsorship",
     ["DE"], [SortedCondition(text="towns with 50,000 people", understood_as="Large towns",
                               kind="town_size", min_people=50_000),
              SortedCondition(text="visa sponsorship", understood_as="Employer sponsors visa",
                              kind="about_the_job")]),
    ("Germany, Ireland, UK, Switzerland, Netherlands, Belgium or Italy",
     ["DE", "IE", "GB", "CH", "NL", "BE", "IT"], []),
])
def test_one_reading_preserves_countries_and_computable_conditions(text, countries, conditions):
    class OneReading:
        calls = []

        def generate(self, output, **request):
            self.calls.append(request)
            assert output is LocationInterpretation
            return output(understood_as="The requested places and conditions.",
                          limits_countries=True, countries=countries, places=[],
                          conditions_about_places=[c for c in conditions
                                                   if c.kind != "about_the_job"],
                          conditions_about_the_job=[c for c in conditions
                                                    if c.kind == "about_the_job"],
                          outside_supported_area=[])

        def research(self, **request):
            raise AssertionError("Computable conditions need no web request")

    client = OneReading()
    plan = interpret_location(client, text)
    assert len(client.calls) == 1 and client.calls[0]["reasoning"]
    assert plan.countries == countries
    assert len(plan.conditions) == len(conditions)
    for expected, checked in zip(conditions, plan.conditions, strict=True):
        assert checked.text == expected.text
        if expected.kind == "near":
            assert checked.max_minutes == 45 and checked.travel_mode == "transit"
            assert checked.anchor.min_share_of_country == 0.003 and checked.anchor.to_centre
        elif expected.kind == "town_size":
            assert checked.min_people == 50_000 and checked.status == "applied"
        else:
            assert checked.kind == "about_job" and checked.status == "not_checked"
    # Non-location wishes about the job stay in conditions for scoring, never in not_checked_yet.
    assert plan.not_checked_yet == []


def test_job_preferences_written_in_the_location_box_do_not_leave_places_unchecked():
    plan = plan_from(
        "anywhere, no night shifts",
        understanding(limits_countries=False, conditions_about_the_job=["no night shifts"]),
    )
    assert plan.broad and plan.not_checked_yet == []


@pytest.mark.parametrize("failure", [AIInvalidOutput("Invalid format"),
                                     AILimitReached("Monthly limit reached")])
def test_combined_format_fallback_preserves_conditions_but_never_bypasses_limits(failure):
    class FormatClient:
        calls = []

        def generate(self, output, **request):
            self.calls.append(output)
            if output is LocationInterpretation:
                raise failure
            if output is LocationUnderstanding:
                return understanding(countries=["IE"], conditions_about_places=["50,000 people"])
            assert output is SortedConditions
            return output(conditions=[SortedCondition(
                text="50,000 people", understood_as="Towns with at least 50,000 people",
                kind="town_size", min_people=50_000)])

    client = FormatClient()
    if isinstance(failure, AILimitReached):
        with pytest.raises(AILimitReached):
            interpret_location(client, "Nursing jobs in Ireland, towns with 50,000 people")
        assert client.calls == [LocationInterpretation]
    else:
        plan = interpret_location(client, "Nursing jobs in Ireland, towns with 50,000 people")
        assert plan.countries == ["IE"] and plan.conditions[0].min_people == 50_000
        assert client.calls == [LocationInterpretation, LocationUnderstanding, SortedConditions]


def test_named_place_adds_its_country():
    place = Place(name="Munich", local_name="München", country="DE", kind="city", radius_km=50)
    plan = plan_from("Munich", understanding(places=[place]))
    assert plan.countries == ["DE"] and not plan.broad


def test_unlimited_description_searches_everywhere_and_keeps_notes():
    plan = plan_from(
        "a city by the sea",
        understanding(limits_countries=False, conditions_about_places=["city by the sea"]),
    )
    assert plan.broad and plan.not_checked_yet == ["city by the sea"]


def test_places_outside_the_supported_area_are_reported():
    plan = plan_from("Tokyo", understanding(outside_supported_area=["Tokyo"], countries=[]))
    assert plan.broad and plan.outside_supported_area == ["Tokyo"]


def test_search_words_are_tidied():
    terms = [
        SearchTerm(text="Hardware  Engineer", language="en", kind="job_title"),
        SearchTerm(text="hardware engineer", language="en", kind="job_title"),
        SearchTerm(text="Leistungselektronik", language="de", kind="field_or_skill"),
        SearchTerm(text="Hardwareentwickler", language="de", kind="job_title"),
        SearchTerm(text="Ingénieur", language="fr", kind="job_title"),
    ]
    tidy = tidy_terms(terms, ["en", "de"])
    assert [(t.language, t.text) for t in tidy] == [
        ("en", "Hardware Engineer"),
        ("de", "Hardwareentwickler"),
        ("de", "Leistungselektronik"),
    ]


def test_search_words_per_language_are_capped():
    terms = [SearchTerm(text=f"Title {i}", language="en", kind="job_title") for i in range(40)]
    assert len(tidy_terms(terms, ["en"])) == 16
