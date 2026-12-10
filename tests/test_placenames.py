import pytest

from jobcu.placenames import OTHER, countries_in, is_europe_wide


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Dublin, Ireland", {"IE"}),
        ("Swords, Co. Dublin", {"IE"}),
        ("London, England", {"GB"}),
        ("Belfast, Northern Ireland", {"GB"}),
        ("Cambridge, UK", {"GB"}),
        ("York, United Kingdom", {"GB"}),
        ("München", {"DE"}),
        ("Oberpfaffenhofen, Bavaria", {"DE"}),
        ("Berlin, DE", {"DE"}),
        ("Ireland, Limerick", {"IE"}),
        ("Zürich or Geneva", {"CH"}),
        ("Dublin, Ireland; London, England", {"IE", "GB"}),
        # The same town names elsewhere in the world.
        ("Dublin, CA", {OTHER}),
        ("Dublin, Ohio", {OTHER}),
        ("Cambridge, MA", {OTHER}),
        ("New York", {OTHER}),
        ("USA, Remote", {OTHER}),
        ("Remote - US", {OTHER}),
        ("Sydney, Australia", {OTHER}),
        # US states and Canadian provinces whose codes match European countries (DE, NL, MT, SK).
        ("Wilmington, DE", {OTHER}),
        ("Dover, DE", {OTHER}),
        ("Atlantic City, NJ; Baltimore, MD; Wilmington, DE", {OTHER}),
        ("Bozeman, MT", {OTHER}),
        ("St. John's, NL", {OTHER}),
        ("Saskatoon, SK", {OTHER}),
        ("Engen, DE", {"DE"}),
        ("Remote, DE", {"DE"}),
        ("Remote, NJ; Remote, DE", {OTHER}),
        ("Berlin, DE; Austin, TX", {"DE", OTHER}),
        ("Eindhoven, NL", {"NL"}),
        ("Valletta, MT", {"MT"}),
        ("Bratislava, SK", {"SK"}),
        # Nothing to tell.
        ("Remote", set()),
        ("", set()),
        (None, set()),
    ],
)
def test_countries_in_location_text(text, expected):
    assert countries_in(text) == expected


def test_europe_wide_locations():
    assert is_europe_wide("Remote - EMEA")
    assert is_europe_wide("Anywhere in Europe")
    assert not is_europe_wide("Remote")
    assert not is_europe_wide("Dublin, Ireland")
