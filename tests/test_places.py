"""The town list Jobcu ships and the distances it measures."""

from jobcu import places
from jobcu.countries import COUNTRIES
from jobcu.location import Place
from jobcu.sources.matching import matches_places
from jobcu.text import normalise


def test_towns_are_found_by_their_english_and_local_names():
    munich = places.find("Munich", "DE")
    assert munich is not None and munich.country == "DE"
    assert places.find("München", "DE") == munich
    assert places.find("Muenchen", "DE") == munich
    # The biggest town wins when several share a name, and the country narrows it down.
    assert places.find("Cambridge", "GB").country == "GB"
    assert places.find("Dublin", "IE").people > 500_000
    assert places.find("Nowhere at all", "IE") is None
    assert places.find("Munich", "IE") is None


def test_shortened_names_in_job_ads_still_find_the_town():
    assert places.find("Ottobrunn", "DE").name.startswith("Ottobrunn")
    assert places.find("Halle", "DE").name.startswith("Halle")
    assert places.find("Frankfurt", "DE").people > 500_000


def test_locate_reads_the_town_out_of_a_job_location():
    assert places.locate("Ireland, Limerick", "IE").name == "Limerick"
    assert places.locate("Garching bei München, Bayern", "DE").name.startswith("Garching")
    assert places.locate("Frankfurt am Main, Germany", "DE").name == "Frankfurt am Main"
    assert places.locate("Remote", "DE") is None
    # A district or county named after a big town isn't that town (a real Adzuna location).
    assert places.locate("Unterhaching, München (Kreis)", "DE").name == "Unterhaching"
    assert places.locate("Gilching, Starnberg (Kreis)", "DE").name == "Gilching"
    assert places.locate("Ballincollig, Co. Cork", "IE").name == "Ballincollig"
    assert places.locate("München (Kreis)", "DE").name == "Munich"  # nothing more precise
    assert places.locate("Moosach, München", "DE").name == "Munich"  # a part of the city
    assert places.locate("", "DE") is None


def test_states_and_nations_are_never_read_as_a_town():
    # Each of these also names a town: Sachsen bei Ansbach, Brandenburg an der Havel, Schleswig,
    # a village called Wales, Česká.
    for text, country in [("Sachsen", "DE"), ("Sachsen-Anhalt", "DE"), ("Brandenburg", "DE"),
                          ("Schleswig-Holstein", "DE"), ("Sachsen, Deutschland", "DE"),
                          ("Wales", "GB"), ("Česká republika", "CZ")]:
        assert places.locate(text, country) is None, text
    assert places.locate("Dresden, Sachsen", "DE").name == "Dresden"
    assert places.locate("Cardiff, Wales", "GB").name == "Cardiff"
    assert places.locate("Brandenburg an der Havel", "DE").name == "Brandenburg an der Havel"
    assert places.locate("Berlin", "DE").name == "Berlin"  # a city state is a town too


def test_england_s_regions_are_no_towns_but_london_is():
    # Search 15: Adzuna's "West Yorkshire, Yorkshire And The Humber" was the hamlet of Humber.
    for text in ("Yorkshire And The Humber", "West Yorkshire, Yorkshire And The Humber",
                 "Yorkshire and Humber", "East Midlands", "South East England"):
        assert places.locate(text, "GB") is None, text
    assert places.locate("Leeds, West Yorkshire, Yorkshire And The Humber", "GB").name == "Leeds"
    assert places.locate("Nottingham, East Midlands", "GB").name == "Nottingham"
    assert places.locate("London", "GB").name == "London"
    assert places.locate("Greater London", "GB").name == "London"


def test_a_region_is_no_town_only_in_its_own_country():
    # Munster is a province of Ireland and a town in Germany, France and Austria, and Thüringen a
    # German state and a town in Austria.
    assert places.locate("Munster", "IE") is None
    assert places.locate("Cork, Munster", "IE").name == "Cork"
    assert places.locate("Munster", "DE") is not None
    assert places.locate("Munster", "FR").name == "Munster"
    assert places.locate("Munster", "AT").name == "Münster"
    assert places.locate("Thüringen", "AT").name == "Thüringen"
    assert places.locate("Thüringen", "DE") is None
    assert places.locate("Erfurt, Thüringen", "DE").name == "Erfurt"
    # Ulster lies in two countries.
    assert places.locate("Ulster", "GB") is None
    assert places.locate("Ulster", "IE") is None
    # Abroad a region's name is a town only if a town has that whole name: no Baden or Hölstein
    # is read out of a German state.
    for text, country in [("Baden-Württemberg", "AT"), ("Baden-Württemberg", "CH"),
                          ("Baden-Württemberg", "FR"), ("Schleswig-Holstein", "CH"),
                          ("Munster", "GB"), ("Northern Ireland", "IE"), ("Sachsen", "GB")]:
        assert places.locate(text, country) is None, (text, country)
    # With no country there's no telling the province from the town.
    assert places.locate("Munster") is None
    assert places.locate("Sachsen") is None


def test_a_location_that_spells_a_name_out_means_that_town():
    # Names are compared without accents, so these towns share one and the bigger stands for it.
    lower_saxony = places.find_region("Lower Saxony", "DE").code
    for text in ("Munster, Örtze", "Munster", "Munster, Germany", "MUNSTER"):  # a real job's place
        town = places.locate(text, "DE")
        assert town.name == "Munster" and town.lies_in(lower_saxony), text
    for text in ("Münster", "Münster, Nordrhein-Westfalen", "MÜNSTER", "Muenster"):
        assert places.locate(text, "DE").people > 300_000, text
    assert places.find("Munster", "DE").people > 300_000
    assert places.locate("Lohne", "DE").name == "Lohne"
    assert places.locate("Löhne", "DE").name == "Löhne"
    assert places.locate("Pöcking", "DE").name == "Pöcking"
    assert places.locate("Pocking", "DE").name == "Pocking"
    assert places.locate("Roßbach", "DE") == places.locate("Rossbach", "DE")  # one spelling
    # Elsewhere the bigger town still stands for the name: Bistrița and Perama are also villages.
    assert places.locate("Bistrița", "RO").people > 50_000
    assert places.locate("Perama", "GR").people > 20_000
    assert places.locate("St. Helens", "GB").people > 100_000


def test_a_district_after_its_town_is_that_town():
    assert places.locate("Wietmarschen-Lohne", "DE").name == "Wietmarschen"  # not Löhne
    assert places.locate("Hamburg-Wandsbek", "DE").name == "Hamburg"
    assert places.locate("Stuttgart-Vaihingen, Baden-Württemberg", "DE").name == "Stuttgart"
    for town in ("Castrop-Rauxel", "Baden-Baden", "Villingen-Schwenningen"):
        assert places.locate(town, "DE").name == town


def test_merged_municipalities_are_towns():
    # GeoNames keeps them only as administrative records, so `cities1000` left them out: search
    # 12's jobs in them stayed pending with "Jobcu doesn't know where X is".
    for name, people, latitude, longitude in [("Stutensee", 25_000, 49.09, 8.48),
                                              ("Waldbronn", 13_000, 48.93, 8.48),
                                              ("Pfinztal", 18_000, 48.99, 8.54),
                                              ("Ohrdruf", 9_000, 50.82, 10.73)]:
        town = places.locate(f"{name}, Germany", "DE")
        assert town.name == name and town.people >= people, name
        assert abs(town.latitude - latitude) < 0.1 and abs(town.longitude - longitude) < 0.1
        assert places.find(name, "DE") == town
        assert town in places.towns_in("DE")
    assert places.locate("Germany-Waldbronn", "DE").name == "Waldbronn"
    assert places.locate("Stutensee, Karlsruhe (Kreis)", "DE").name == "Stutensee"
    # It's found inside other words, and has its region like any town.
    assert places.locate("Werk Stutensee", "DE").name == "Stutensee"
    assert places.find("Stutensee", "DE").lies_in("DE.01")


def test_a_town_keeps_its_row_when_people_shorten_its_name():
    assert places.locate("Schwandorf, Germany", "DE").name == "Schwandorf in Bayern"
    assert places.locate("Weinstadt", "DE").name == "Weinstadt-Endersbach"
    assert sum(town.name.startswith("Schwandorf") for town in places.towns_in("DE")) == 1


def test_st_and_sankt_are_the_same_word():
    for name in ("St. Wendel", "Sankt Wendel"):
        assert places.locate(f"{name}, Germany", "DE").name == "Sankt Wendel"
    assert places.locate("St. Augustin", "DE") == places.locate("Sankt Augustin", "DE")
    assert places.locate("St Albans", "GB").name == "St Albans"


def test_towns_that_were_listed_stand_for_what_they_did():
    assert places.find("Munich", "DE").people > 1_000_000
    assert places.locate("Frankfurt", "DE").name == "Frankfurt am Main"
    assert places.locate("Frankfurt am Main, Germany", "DE").name == "Frankfurt am Main"
    weingarten = [town for town in places.named("Weingarten") if town.country == "DE"]
    assert [town.district for town in weingarten] == ["DE.K.08436", "DE.K.08215", "DE.K.07334"]
    assert places.locate("Weingarten", "DE") == weingarten[0]
    assert places.locate("Unterhaching, München (Kreis)", "DE").name == "Unterhaching"
    assert places.locate("Neuried", "DE").district == "DE.K.09184"  # not the bigger one in Baden
    assert places.locate("Büchen", "DE").district == "DE.K.01053"  # not Buchen in the Odenwald


def test_a_much_bigger_municipality_takes_a_name_over():
    assert places.locate("Schenefeld", "DE").district == "DE.K.01056"  # by Hamburg, 20,000 people


def test_villages_count_when_a_location_names_one_outright():
    for text, country, name in [("Parsdorf", "DE", "Parsdorf"),
                                ("Parsdorf, Bavaria, Germany", "DE", "Parsdorf"),
                                ("85599 Parsdorf", "DE", "Parsdorf"),
                                ("Parsdorf, Ebersberg (Kreis)", "DE", "Parsdorf"),
                                ("Parsdorf  Germany", "DE", "Parsdorf"),
                                ("Heimstetten,DEU", "DE", "Heimstetten"),
                                ("Kesselsdorf-Saxony-Germany", "DE", "Kesselsdorf"),
                                ("Whiteley", "GB", "Whiteley"),
                                ("Whiteley, Hampshire, UK", "GB", "Whiteley"),
                                ("Woodchester, UK", "GB", "Woodchester"),
                                ("Effingham", "GB", "Effingham"),
                                ("Burnfoot, Ireland", "IE", "Burnfoot")]:
        assert places.locate(text, country).name == name, text
    # A town named besides it is what the journey is measured to, as before.
    assert places.locate("Parsdorf bei München", "DE").name == "Munich"
    assert places.locate("Whiteley, Fareham", "GB").name == "Fareham"
    whiteley = places.locate("Whiteley", "GB")
    assert 50.8 < whiteley.latitude < 51
    assert whiteley.lies_in(places.find_region("Hampshire", "GB").code)


def test_a_village_is_never_found_where_it_is_not_named():
    assert places.locate("Field Service Parsdorf", "DE") is None  # not a whole piece
    assert places.locate("Whiteley", "DE") is None
    assert places.locate("Parsdorf") is None  # no country: a name alone doesn't tell it
    assert places.locate("Parsdorf", "DE", villages=False) is None
    # Nothing but a location goes through here: villages are no reference towns, and don't take
    # a county's or a place abroad's place.
    assert places.find("Parsdorf", "DE") is None
    assert all(town.name != "Parsdorf" for town in places.towns_in("DE"))
    assert places.locate("Sachsen, St.-Parsdorf-Str 38", "DE") is None  # a street


def test_names_that_do_not_say_which_village_are_left_out():
    # Several villages far apart: an open question beats a wrong journey.
    for text, country in [("Broad Oak", "GB"), ("Farringdon", "GB"), ("Wallau", "DE")]:
        assert places.locate(text, country) is None, text
    # A region, a landscape, a word or a place abroad, each also the name of a village somewhere.
    for text, country in [("Ashfield", "GB"), ("Surrey", "GB"), ("Bodensee", "DE"), ("Field", "GB"),
                          ("Germany-Field", "DE"), ("Warsaw, Poland, More...", "GB"),
                          ("Moscow", "GB"), ("Remote", "GB"), ("Home-Based - GBR", "GB")]:
        assert places.locate(text, country) is None, text
    # Each stays what it was for a person's own condition: "Ashfield" is a council district.
    assert places.find_region("Ashfield", "GB").level == "area"


def test_every_village_is_in_a_country_with_its_own_export():
    villages = places._villages()
    assert {country for country, _ in villages} == {"DE", "GB", "IE"}
    assert len(villages) > 50_000
    towns = {(town.country, normalise(town.name)) for entries in places._towns().values()
             for town in entries}
    assert not towns & set(villages)  # a listed town's name needs no village


def test_distances_are_about_right():
    munich = places.find("Munich", "DE")
    garching = places.locate("Garching", "DE")
    berlin = places.find("Berlin", "DE")
    assert 10 < places.distance_km(munich, garching) < 20
    assert 480 < places.distance_km(munich, berlin) < 520
    assert places.distance_km(munich, munich) == 0


def test_nearby_towns_count_as_the_place_someone_asked_for():
    munich = Place(name="Munich", local_name="München", country="DE", kind="city", radius_km=50)
    assert matches_places([munich], "DE", "Garching bei München")
    assert matches_places([munich], "DE", "Fürstenfeldbruck")
    assert not matches_places([munich], "DE", "Ingolstadt")  # 70 km away
    assert not matches_places([munich], "DE", "Berlin, Germany")
    close = Place(name="Munich", local_name="München", country="DE", kind="city", radius_km=5)
    assert not matches_places([close], "DE", "Garching")
    assert matches_places([close], "DE", "München-Schwabing")
    # Without a distance, "around the city" is as wide as the job sites' own filters.
    plain = Place(name="Munich", local_name="München", country="DE", kind="city", radius_km=None)
    assert matches_places([plain], "DE", "Garching")
    assert not matches_places([plain], "DE", "Ingolstadt")
    # A region matches its towns, sub-regions, parent regions and bare country, not other regions.
    bavaria = Place(name="Bavaria", local_name="Bayern", country="DE", kind="region",
                    radius_km=None)
    assert matches_places([bavaria], "DE", "Ingolstadt, Bayern")
    assert matches_places([bavaria], "DE", "Munich, Germany")
    assert matches_places([bavaria], "DE", "Germany")
    assert not matches_places([bavaria], "DE", "Hamburg")
    england = Place(name="England", local_name="England", country="GB", kind="region",
                    radius_km=None)
    assert matches_places([england], "GB", "London, UK")
    assert matches_places([england], "GB", "Cambridge, United Kingdom")
    assert matches_places([england], "GB", "Essex, UK")
    assert matches_places([england], "GB", "South East England")
    assert matches_places([england], "GB", "United Kingdom")
    assert matches_places([england], "GB", "England; Edinburgh")
    assert matches_places([england], "GB", "London - UK; Edinburgh - UK")
    assert not matches_places([england], "GB", "Edinburgh, UK")
    assert not matches_places([england], "GB", "Cardiff, Wales")
    assert not matches_places([england], "GB", "Belfast, Northern Ireland")
    assert not matches_places([england], "GB", "Scotland, UK")
    assert not matches_places([england], "GB", "Remote, Scotland")
    assert matches_places([england], "IE", "Cork, Ireland")
    # A broader enclosing region is not silently dropped when asking for a county.
    essex = Place(name="Essex", local_name="Essex", country="GB", kind="region", radius_km=None)
    assert matches_places([essex], "GB", "England")
    assert not matches_places([essex], "GB", "Kent")
    # A German district resolves to its enclosing state; Lower Saxony does not match Saxony.
    saxony = Place(name="Saxony", local_name="Sachsen", country="DE", kind="region", radius_km=None)
    assert matches_places([saxony], "DE", "Landkreis Bautzen")
    assert not matches_places([saxony], "DE", "Lower Saxony")
    # A village is measured like a town.
    assert matches_places([munich], "DE", "Parsdorf, Bavaria, Germany")
    assert not matches_places([close], "DE", "Parsdorf")
    # Named cities keep bare-country, multi-workplace and reachable-region listings so full ads
    # can resolve the real workplace, while rejecting distant towns and unreachable regions.
    wide_cardiff = Place(name="Cardiff", local_name="Cardiff", country="GB", kind="city",
                         radius_km=120)
    assert matches_places([wide_cardiff], "GB", "United Kingdom")
    assert matches_places([wide_cardiff], "GB", "Edinburgh (+ 2 others)")
    assert matches_places([wide_cardiff], "GB", "South West England")
    assert matches_places([wide_cardiff], "GB", "Wales")
    assert matches_places([wide_cardiff], "GB", "Edinburgh; Wales")
    assert not matches_places([wide_cardiff], "GB", "Northern Ireland")
    assert not matches_places([wide_cardiff], "GB", "Edinburgh, UK")
    narrow_munich = Place(name="Munich", local_name="München", country="DE", kind="city",
                          radius_km=25)
    assert matches_places([narrow_munich], "DE", "Germany")
    assert matches_places([narrow_munich], "DE", "Bayern")
    assert matches_places([narrow_munich], "DE", "Stuttgart; Bayern")
    assert matches_places([narrow_munich], "DE", "Stuttgart (+ 3 weitere Standorte)")
    assert not matches_places([narrow_munich], "DE", "Brandenburg")


def test_the_shipped_list_covers_every_supported_country():
    towns = {town for entries in places._towns().values() for town in entries}
    assert len(towns) > 50_000
    assert {town.country for town in towns} == set(COUNTRIES)


def test_every_town_knows_its_state_and_district():
    radeberg = places.find("Radeberg", "DE")
    assert radeberg.lies_in("DE.13")  # Saxony
    assert radeberg.lies_in("DE.K.14625") and not radeberg.lies_in("DE.K.14612")  # Bautzen
    assert places.find("Clacton-on-Sea", "GB").lies_in(places.find_region("Essex", "GB").code)
    assert places.region_inside(places.find_region("Essex", "GB").code, "GB.ENG")
    assert places.region_inside(places.find_region("South East England", "GB").code, "GB.ENG")
    assert places.region_inside("DE.K.14625", "DE.13")
    assert not places.region_inside("GB.SCT", "GB.ENG")
    assert places.find("Cork", "IE").lies_in(places.find_region("County Cork", "IE").code)


def test_regions_are_found_by_their_english_local_and_short_names():
    for name in ("Saxony", "Sachsen", "Freistaat Sachsen"):
        assert places.find_region(name, "DE").code == "DE.13"
    for name in ("Landkreis Bautzen", "Bautzen district", "Kreis Bautzen", "Bautzen"):
        assert places.find_region(name, "DE").name == "Landkreis Bautzen"
    # A state wins over a district of the same name, and the country must match.
    assert places.find_region("Brandenburg", "DE").level == "region"
    assert places.find_region("Wales", "GB").level == "region"
    assert places.find_region("Saxony", "GB") is None
    assert places.find_region("Atlantis", "DE") is None


def test_englands_nine_regions_are_made_of_its_counties():
    shipped = {region.code for regions in places._regions().values() for region in regions
               if region.code.startswith("GB.ENG.") and region.level == "district"}
    members = [code for districts in places._ENGLISH_MEMBERS.values() for code in districts]
    # Every county and unitary authority is in exactly one region (a rebuilt town list with a
    # new county must give it one).
    assert sorted(members) == sorted(shipped)
    assert places.find_region("East Midlands", "GB").code == "GB.ENG.TLF"
    assert places.find_region("North East England", "GB").level == "region"
    assert places.find("Nottingham", "GB").lies_in("GB.ENG.TLF")
    assert places.find("Hitchin", "GB").lies_in("GB.ENG.TLH")
    assert not places.find("Reading", "GB").lies_in("GB.ENG.TLF")
    assert places.region_inside(places.find_region("Nottinghamshire", "GB").code, "GB.ENG.TLF")
    assert not places.region_inside("DE.13", "GB.ENG.TLF")


def test_english_council_districts_are_areas_inside_their_county():
    # Search 9: "Thanet" and "Castle Point" were answered as far-right places to avoid, but no
    # town has those names, so Margate and Canvey Island passed.
    thanet = places.find_region("Thanet", "GB")
    assert thanet.level == "area" and thanet.name == "Thanet District"
    margate = places.find("Margate", "GB")
    assert margate.lies_in(thanet.code) and margate.lies_in(places.find_region("Kent", "GB").code)
    assert not places.find("Canterbury", "GB").lies_in(thanet.code)
    for name in ("Castle Point", "Ashfield", "Amber Valley", "Cannock Chase"):
        assert places.find_region(name, "GB").level == "area", name


def test_a_uk_postcode_or_an_eircode_is_the_town_it_lies_in():
    # Search 9: Reed gave "BB113BP" and "OX281AE" as the place, so no condition could be checked.
    assert places.locate("BB113BP", "GB").name == "Burnley"
    assert places.locate("OX28 1AE", "GB").name == "Witney"
    assert places.locate("BT71JL", "GB").name == "Belfast"
    assert places.locate("S2 4AB", "GB").name == "Sheffield"  # a city's district stays the city
    assert places.locate("CB22", "GB") is not None  # a postcode district alone
    assert places.locate("Cork T12 X70A", "IE").name == "Cork"
    assert places.locate("D02 XY45", "IE").name == "Dublin"
    # A town named in the text wins over its postcode, and a postcode only counts in its country.
    assert places.locate("Watford WD17 1AA", "GB").name == "Watford"
    assert places.locate("BB113BP", "DE") is None
    assert places.locate("Great Britain", "GB") is None


def test_a_card_adds_the_town_to_a_bare_postcode():
    from jobcu.pipeline import readable_place
    from jobcu.sources.base import FoundJob

    def card_place(text):
        return readable_place(FoundJob(source="reed", source_job_id="1", url="u", title="t",
                                       location_text=text, country="GB"))

    assert card_place("BB113BP") == "BB113BP, near Burnley"
    assert card_place("Burnley BB11 3BP") == "Burnley BB11 3BP"
    assert card_place("Burnley, Lancashire") == "Burnley, Lancashire"
    assert card_place(None) is None


def test_official_populations_replace_older_figures_for_the_town_itself(tmp_path):
    import gzip

    towns = tmp_path / "places.csv.gz"
    with gzip.open(towns, "wt", encoding="utf-8") as file:
        file.write("Braunschweig,DE,52.27,10.52,244715,DE.06,DE.K.03101,\n"
                   "Berlin,DE,52.52,13.41,3426354,DE.16,DE.K.11000,\n"
                   # A city's part lists the city among its names.
                   "Wittenau|Berlin,DE,52.59,13.33,24726,DE.16,DE.K.11000,\n"
                   # Two towns of one district that shorten to the same word.
                   "Neustadt am Kulm,DE,49.83,11.83,1145,DE.02,DE.K.09374,\n"
                   "Neustadt an der Waldnaab,DE,49.73,12.17,5900,DE.02,DE.K.09374,\n"
                   "Braunschweig,DE,48.00,9.00,3000,DE.01,DE.K.08999,\n")
    official = tmp_path / "official_people.csv"
    official.write_text("# Columns: district, town, people.\n"
                        "DE.K.11000,Berlin,3685265\n"
                        "DE.K.03101,Braunschweig,252962\n"
                        "DE.K.09374,Neustadt a.d.Waldnaab,6057\n", encoding="utf-8")
    loaded = places._towns(towns, official)
    people = {(town.name, town.district): town.people
              for entries in loaded.values() for town in entries}
    assert people[("Braunschweig", "DE.K.03101")] == 252962
    assert people[("Berlin", "DE.K.11000")] == 3685265
    assert people[("Wittenau", "DE.K.11000")] == 24726
    assert people[("Neustadt an der Waldnaab", "DE.K.09374")] == 6057
    assert people[("Neustadt am Kulm", "DE.K.09374")] == 1145
    # Another district's town of the same name keeps its own figure.
    assert people[("Braunschweig", "DE.K.08999")] == 3000


def test_braunschweig_counts_as_a_city_with_a_fair_share_of_germanys_people():
    # 0.3% of Germany is about 250,500 people; the official figure is 252,962.
    smallest = places.people_for_share(0.003, COUNTRIES["DE"].people)
    assert places.find("Braunschweig", "DE").people >= smallest
    assert places.find("Chemnitz", "DE").people < smallest


def test_towns_named_lists_every_town_a_location_names_and_no_region():
    # A job board lists every town of a several-town ad; `locate` reads the biggest of them.
    listed = places.towns_named("Dortmund, Essen, Ruhr, Aachen, Köln", "DE")
    assert [town.name for town in listed][:2] == ["Dortmund", "Essen"]
    assert "Köln" in [town.name for town in listed]
    assert places.locate("Dortmund, Essen, Ruhr, Aachen, Köln", "DE").name == "Köln"
    # Google's way: the first town and a count of the others.
    assert [town.name for town in places.towns_named("Dortmund (+ 9 weitere Standorte)",
                                                     "DE")] == ["Dortmund"]
    assert places.towns_named("Bayern", "DE") == []
    assert places.towns_named(None, "DE") == []
