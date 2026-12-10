"""Rebuilds the list of main railway stations Jobcu ships (src/jobcu/data/stations.csv).

Google Maps' journey to a city's centre includes the local trip from the station, and a person who
lives in the city can live by the station. Measured on real public-transport checks, a main station
was up to about 35 minutes nearer than the centre (Stevenage to London: 55 minutes to the centre,
38 to King's Cross), which decides jobs under a 50-minute limit.

GeoNames has no field saying which station is a city's main one. Multi-terminus hubs and curated
towns are listed in `MAIN_STATIONS`; every other qualifying town across all 30 supported European
countries (at least 0.3% of the country's people or 100,000 inhabitants, minimum 25,000) is matched
automatically from GeoNames' railway stations (`RSTN`) using multilingual central/main station
naming, town-name matching, Wikipedia/GeoNames alternate-name prominence, and distance to the town
centre, while excluding tram/metro/freight/airport/historical stops and arcminute-rounded points.
A town with no reliable station match is measured to its centre, as before. Every listed station
must lie within the town's reach (`places.reach_km`), which is why Bristol Parkway is not listed.

Usage:
    uv run python tools/update_stations.py
    uv run python tools/update_stations.py --cache /tmp/geonames_cache

GeoNames data is licensed CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/), credited in
README.md and in the file's first line.
"""

import argparse
import csv
import gzip
import io
import re
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from jobcu import places  # noqa: E402
from jobcu.countries import COUNTRIES  # noqa: E402
from jobcu.text import normalise  # noqa: E402

DUMP = "https://download.geonames.org/export/dump"
TARGET = ROOT / "src" / "jobcu" / "data" / "stations.csv"
STATION_CODES = {"RSTN", "RSTP"}

# Towns eligible for automatic selection: at least 0.3% of the country's people or 100,000
# inhabitants, with a floor of 25,000 so smaller countries still cover their regional centres
# without picking minor rural stops.
MIN_AUTOMATIC_PEOPLE = 25_000
AUTOMATIC_POPULATION_CAP = 100_000
AUTOMATIC_COUNTRY_SHARE = 0.003
MIN_AUTOMATIC_SCORE = 20.0
MAX_AUTOMATIC_NON_CENTRAL_KM = 4.5

# Towns whose old main-line stations in GeoNames are no longer heavy-rail stations
# (Oldham's old rail stations converted to Metrolink tram stops in 2014).
EXCLUDED_TOWNS = frozenset({("GB", "Oldham")})

# By town name in Jobcu's town list, the names as GeoNames writes them. Used for multi-terminus
# hubs and curated overrides where several termini serve different directions or GeoNames names
# the main station unexpectedly.
MAIN_STATIONS: dict[str, dict[str, list[str]]] = {
    "AT": {
        "Vienna": ["Wien Hauptbahnhof", "Wien Westbahnhof", "Wien Meidling", "Wien Mitte"],
    },
    "BE": {
        "Brussels": [
            "Bahnhof Bruxelles-Central/Brussel-Centraal",
            "Brussels-South railway station",
            "Brussels-North Railway Station",
        ],
        "Gent": ["Gent-Sint-Pieters station"],
    },
    "DE": {
        "Berlin": ["Berlin Hauptbahnhof", "Berlin Südkreuz", "Berlin Gesundbrunnen (S)",
                   "Berlin Ostbahnhof", "Bahnhof Berlin Ostkreuz"],
        "Hamburg": ["Hamburg Central Station", "Bahnhof Hamburg-Altona", "Hamburg-Harburg"],
        "Munich": ["München Hauptbahnhof", "München-Ostbahnhof", "Bahnhof München-Pasing"],
        "Köln": ["Köln Hauptbahnhof", "Köln Messe/Deutz station"],
        "Frankfurt am Main": ["Frankfurt Hauptbahnhof", "Frankfurt South Station"],
        "Düsseldorf": ["Düsseldorf Hauptbahnhof"],
        "Stuttgart": ["Stuttgart Hauptbahnhof"],
        "Essen": ["Essen Hauptbahnhof"],
        "Dortmund": ["Dortmund Hauptbahnhof"],
        "Bremen": ["Hauptbahnhof Bremen"],
        "Nuremberg": ["Nuremberg Central Station"],
        "Hannover": ["Hannover Hauptbahnhof"],
        "Duisburg": ["Duisburg Hauptbahnhof"],
        "Bochum": ["Bochum Hbf"],
        "Wuppertal": ["Wuppertal Hauptbahnhof"],
        "Bielefeld": ["Bielefeld Railway Station"],
        "Bonn": ["Bonn Central Station"],
        "Münster": ["Münster (Westfalen) Hbf"],
        "Mannheim": ["Mannheim Hauptbahnhof"],
        "Augsburg": ["Augsburg Hauptbahnhof"],
        "Wiesbaden": ["Wiesbaden Central Station"],
        "Karlsruhe": ["Karlsruhe Hauptbahnhof"],
        "Aachen": ["Aachen Hauptbahnhof"],
        "Mönchengladbach": ["Mönchengladbach Hbf"],
        "Kiel": ["Hauptbahnhof Kiel"],
        "Leipzig": ["Leipzig Central Station"],
        "Dresden": ["Dresden Hauptbahnhof", "Dresden-Neustadt"],
        "Gelsenkirchen": ["Gelsenkirchen Hauptbahnhof"],
        "Braunschweig": ["Braunschweig Hauptbahnhof"],
    },
    "ES": {
        "Madrid": ["Madrid Atocha Railway Station", "Madrid Chamartín railway station"],
    },
    "FR": {
        "Paris": [
            "Gare de Nord", "Gare de Paris-Est", "Gare de Paris-Lyon",
            "Gare de Paris-Austerlitz", "Gare de Paris-Montparnasse",
            "Gare de Paris-Saint-Lazare",
        ],
        "Lyon": ["Gare de Lyon-Part-Dieu", "Gare de Lyon-Perrache"],
    },
    "GB": {
        "London": ["London Kings Cross", "St Pancras International Railway Station",
                   "Euston railway station", "Marylebone Railway Station",
                   "London Paddington station", "Waterloo Railway Station",
                   "London Victoria station", "London Bridge Railway Station",
                   "Liverpool Street Railway Station", "Fenchurch Street Railway Station",
                   "Stratford Mainline Station", "Clapham Junction Station"],
        "Birmingham": ["Birmingham New Street Railway Station",
                       "Birmingham Moor Street Railway Station"],
        "Glasgow": ["Glasgow Central Station", "Glasgow Queen Street Railway Station"],
        "Manchester": ["Manchester Piccadilly Railway Station", "Manchester Victoria"],
        # GeoNames calls today's Sheffield station by the name of the one closed in 1970.
        "Sheffield": ["Sheffield Victoria"],
        "Leeds": ["Leeds Railway Station"],
        "Edinburgh": ["Edinburgh Waverley Railway Station", "Haymarket Railway Station"],
        "Liverpool": ["Liverpool Lime Street Railway Station"],
        "Bristol": ["Bristol Temple Meads Railway Station"],
        "Cardiff": ["Cardiff Central Railway Station"],
        "Leicester": ["Leicester Railway Station"],
        "Bradford": ["Bradford Interchange", "Bradford Forster Square Railway Station"],
        # Great Victoria Street's point is beside Belfast Grand Central, which replaced it.
        "Belfast": ["Great Victoria Street Railway Station", "Belfast Central railway station"],
        "Reading": ["Reading Railway Station"],
        "Brighton": ["Brighton Railway Station"],
        "Milton Keynes": ["Milton Keynes Central Railway Station"],
        "Luton": ["Luton Railway Station", "Luton Airport Parkway Railway Station"],
        "Coventry": ["Coventry Railway Station"],
        "Nottingham": ["Nottingham Railway Station"],
        "Preston": ["Preston Railway Station"],
        "Swansea": ["Swansea Railway Station"],
        "Newcastle upon Tyne": ["Central Station"],
        "Southend-on-Sea": ["Southend Central Railway Station",
                            "Southend Victoria Railway Station"],
        "Derby": ["Derby Midland Railway Station"],
        "Southampton": ["Southampton Central Railway Station"],
        "Wolverhampton": ["Wolverhampton Railway Station"],
        "Plymouth": ["Plymouth Railway Station"],
        "Stoke-on-Trent": ["Stoke-on-Trent Railway Station"],
        "Northampton": ["Northampton Railway Station"],
        "Portsmouth": ["Portsmouth & Southsea Railway Station",
                       "Portsmouth Harbour Railway Station"],
    },
    "GR": {
        "Athens": ["Athens Larisa Station"],
    },
    "HU": {
        "Budapest": [
            "Budapest Keleti Railway Station", "Budapest-Nyugati Pályaudvar",
            "Budapest-Déli Pályaudvar", "Kelenföld station",
        ],
    },
    "IE": {
        "Dublin": ["Bahnhof Dublin Heuston", "Dublin Connolly railway station"],
        "Galway": ["Galway Ceannt"],
    },
    "IT": {
        "Milan": [
            "Milano Centrale Railway Station", "Milano Porta Garibaldi Railway Station",
            "Milan Cadorna Station",
        ],
        "Rome": ["Roma Termini railway station", "Roma Tiburtina Railway Station"],
        "Turin": ["Torino Porta Nuova railway station", "Torino Porta Susa Railway Station"],
    },
    "NL": {
        "Amsterdam": [
            "Amsterdam Centraal Railway Station", "Station Amsterdam Zuid",
            "Amsterdam Sloterdijk Station",
        ],
        "The Hague": [
            "The Hague Central Railway Station", "Den Haag Hollands Spoor Railway Station",
        ],
    },
    "PT": {
        "Lisbon": ["Lisbon Orient Station", "Santa Apolónia", "Estação do Rossio"],
        "Porto": ["Campanhã railway station", "Estação de São Bento"],
    },
}


@dataclass(frozen=True)
class Candidate:
    """One railway station row from a GeoNames country export."""

    name: str
    alts: tuple[str, ...]
    latitude: float
    longitude: float
    code: str


# Non-mainline, closed, freight, airport or minor-halt entries that GeoNames still tags `RSTN`.
_EXCLUDE_NAME = re.compile(
    r"\b(?:tram|tramway|metro|metropolitana|subway|u[\s-]?bahn|s[\s-]?bahn|funicular|siklo|"
    r"cable\s*car|seilbahn|standseilbahn|cogwheel|trolley|bus\s+station|busbahnhof|ferry|"
    r"maritime|marittima|historical|historic|former|closed|disused|museum|heritage|"
    r"freight|goods|cargo|yard|depot|siding|marshalling|guterbahnhof|rangierbahnhof|"
    r"abstellbahnhof|smistamento|merci|triaj|tavara|rendezo|teher|towarowa|nakladni|"
    r"marchandises|goederen|airport|flughafen|luchthaven|aeroport|aeropuerto|aeroporto|"
    r"lufthavn|lentokentta|flygplats|lotnisko|letisko|letiste|repuloter|aerodrom|souterrain|"
    r"parkway|haltestelle|halte|przystanek|megallohely|pieturas\s+punkts|stop|"
    r"kongressgebaude|convention|harbour|harbor|port|dock|docks)\b"
)

_EXCLUDE_ALT = re.compile(
    r"\b(?:tram|tramway|metropolitana|metro|cable\s*car|funicular|goods\s+station|"
    r"stazione\s+merci|aeroport|airport|flughafen|luchthaven|aeropuerto|aeroporto|"
    r"historical|former|closed|museum)\b"
)

# Multilingual words identifying a city's main / central railway station across Europe.
_CENTRAL = re.compile(
    r"\b(?:hauptbahnhof|hbf|centraal|centrum|central\s+(?:railway\s+|train\s+)?station|"
    r"main\s+(?:railway\s+|train\s+)?station|grand\s+central|gare\s+centrale|"
    r"stazione\s+centrale|centrale|centralstation(?:en)?|sentralstasjon(?:en)?|"
    r"hovedbanegard|hovedbanegaard|glowny|glowna|centralna|hlavni\s+(?:vlakove\s+)?nadrazi|"
    r"hlavna\s+stanica|paarautatieasema|fopalyaudvar|gara\s+centrala|gara\s+de\s+nord|"
    r"termini|centrala\s+stacija|balti\s+jaam|glavni\s+kolodvor|glavna\s+zeljeznicka)\b"
)

# Generic railway-station words stripped to check whether a station is simply named for its town.
_STATION_WORDS = re.compile(
    r"\b(?:railway|train|rail|central|main|station|bahnhof|bf|gare|stazione|estacion|estacio|"
    r"estacao|vasutallomas|palyaudvar|nadrazi|stanica|asema|dworzec|stacja|gara|statie|statia|"
    r"stasjon|banegard|banegaard|stacija|stotis|jaam|stathmos|kolodvor|de|du|d|di|del|do|da|a|"
    r"la|le|zeleznicka|zeljeznicka|ferrocarril|vlakove|hlavni|hlavna|glavni|glavna|"
    r"gelezinkelio|dzelzcela|new)\b"
)

# Cardinal or suburban qualifiers: a secondary/suburban station unless explicitly central.
_CARDINAL_SUBURB = re.compile(
    r"\b(?:nord|noord|north|sud|sued|zuid|south|ost|oost|east|west|vest|mid|mitte|"
    r"suburbie|suburbiu|vorstadt|kulvaros|pohjoinen|etela|ita|lansi|wschod|zachod|polnoc|"
    r"poludnie|est|ouest|sur|norte|este|oeste)\b"
)


def is_arcminute_rounded(latitude: float, longitude: float) -> bool:
    """True when both coordinates sit on an integer arcminute grid (legacy ~1.8 km GeoNames
    entries, such as older Irish, Polish and Hungarian records) rather than a station's point."""
    return (abs(latitude * 60 - round(latitude * 60)) < 0.005
            and abs(longitude * 60 - round(longitude * 60)) < 0.005)


def town_spellings() -> dict[tuple[str, str], tuple[str, ...]]:
    """Normalised alternate spellings of every town in `places.csv.gz` (so "Munich" knows
    "munchen", "Vienna" knows "wien", "The Hague" knows "den haag")."""
    found: dict[tuple[str, str], tuple[str, ...]] = {}
    with gzip.open(places.DATA, "rt", encoding="utf-8") as file:
        for row in csv.reader(line for line in file if not line.startswith("#")):
            names, country, *_ = row
            spellings = names.split("|")
            key = (country, spellings[0])
            if key not in found:
                found[key] = tuple(dict.fromkeys(normalise(s) for s in spellings if normalise(s)))
    return found


def qualifying_towns(country: str) -> list[places.Town]:
    """Big towns in one country that should get a main station when GeoNames has a reliable one."""
    share_cut = places.people_for_share(AUTOMATIC_COUNTRY_SHARE, COUNTRIES[country].people)
    cutoff = min(AUTOMATIC_POPULATION_CAP, max(MIN_AUTOMATIC_PEOPLE, share_cut))
    return [
        town for town in places.towns_in(country)
        if town.people >= cutoff
        and places.part_of(town) is None
        and (country, town.name) not in EXCLUDED_TOWNS
        and places.find(town.name, country) == town
    ]


def _mentions_any(text: str, spellings: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(spelling)}\b", text)
               for spelling in spellings if len(spelling) >= 3)


def _strip_station_words(text: str) -> str:
    return " ".join(_STATION_WORDS.sub(" ", text).split())


def pick_main_station(
    town: places.Town,
    spellings: tuple[str, ...],
    candidates: list[Candidate],
) -> Candidate | None:
    """Chooses the single most likely main railway station for `town` from GeoNames candidates,
    or None when no reliable heavy-rail station lies in reach."""
    reach = places.reach_km(town)
    stripped_spellings = {_strip_station_words(sp) for sp in spellings} - {""}
    best: tuple[float, Candidate] | None = None
    for cand in candidates:
        if cand.code != "RSTN" or is_arcminute_rounded(cand.latitude, cand.longitude):
            continue
        distance = places.km(town.latitude, town.longitude, cand.latitude, cand.longitude)
        if distance > reach:
            continue
        name_norm = normalise(cand.name)
        alt_norms = [normalise(alt) for alt in cand.alts]
        if _EXCLUDE_NAME.search(name_norm) or any(_EXCLUDE_ALT.search(a) for a in alt_norms):
            continue

        name_mentions_town = _mentions_any(name_norm, spellings)
        mentions_town = name_mentions_town or any(_mentions_any(a, spellings) for a in alt_norms)

        # Strip parenthetical region codes ("Oldenburg (Oldb)") and check slash-separated
        # bilingual names ("Fribourg/Freiburg") alongside the full station name.
        bare_name = normalise(re.sub(r"\([^)]*\)", " ", cand.name))
        name_variants = [name_norm, bare_name, *(normalise(p) for p in cand.name.split("/"))]
        stripped = _strip_station_words(name_norm)
        generic_only = stripped == ""
        exact_town_only = any(
            _strip_station_words(v) in stripped_spellings for v in name_variants
        ) or any(_strip_station_words(a) in stripped_spellings for a in alt_norms)

        has_central_name = bool(_CENTRAL.search(name_norm)) or (
            bool(re.search(r"\b(?:c|s|hb|sbb|ville)\b$", stripped)) and name_mentions_town
        )
        has_central_alt = any(_CENTRAL.search(a) for a in alt_norms)
        # Only credit "Central" when it names this town or is a bare generic central station right
        # in the centre (so "Salford Central" doesn't win for Manchester, nor "Schiedam Centrum"
        # for Rotterdam).
        is_central = (has_central_name or has_central_alt) and (
            mentions_town or (generic_only and distance <= 2.5)
        )
        if not is_central and distance > min(reach, MAX_AUTOMATIC_NON_CENTRAL_KM):
            continue

        named_alts = [alt for alt in cand.alts if not alt.isdigit() and len(alt) > 3]
        prominence = min(45.0, len(named_alts) * 2.5)
        is_cardinal = bool(_CARDINAL_SUBURB.search(name_norm)) and not is_central

        # Identity gate: require clear evidence that this is the city's main station rather than
        # an unlabelled tram stop or suburban halt.
        if not (
            is_central
            or exact_town_only
            or (mentions_town and len(named_alts) >= 3 and not is_cardinal)
            or (len(named_alts) >= 6 and distance <= 2.5 and not is_cardinal)
        ):
            continue

        score = 0.0
        if is_central:
            score += 100.0 if has_central_name else 80.0
        if exact_town_only:
            score += 65.0
        if name_mentions_town:
            score += 20.0
        elif mentions_town:
            score += 10.0
        elif distance > 2.5:
            score -= 25.0
        if is_cardinal:
            score -= 15.0
        score += prominence
        score -= distance * 4.0
        if score < MIN_AUTOMATIC_SCORE:
            continue
        if best is None or score > best[0]:
            best = (score, cand)
    return best[1] if best is not None else None


def stations_in(country: str, folder: Path) -> list[Candidate]:
    """Every railway station in GeoNames' export of one country."""
    archive = folder / f"{country}.zip"
    if not archive.exists():
        with httpx.stream("GET", f"{DUMP}/{country}.zip", timeout=300) as reply:
            reply.raise_for_status()
            with archive.open("wb") as file:
                for chunk in reply.iter_bytes():
                    file.write(chunk)
    found: list[Candidate] = []
    with zipfile.ZipFile(archive) as files, files.open(f"{country}.txt") as raw:
        for line in io.TextIOWrapper(raw, encoding="utf-8"):
            cells = line.split("\t")
            if cells[7] in STATION_CODES:
                alts = tuple(alt.strip() for alt in cells[3].split(",") if alt.strip())
                found.append(Candidate(
                    name=cells[1].strip(),
                    alts=alts,
                    latitude=float(cells[4]),
                    longitude=float(cells[5]),
                    code=cells[7],
                ))
    return found


def build_rows(cache_dir: Path) -> list[list]:
    """Builds CSV rows for curated hubs and automatically selected towns across all 30 countries."""
    spellings = town_spellings()
    rows: list[list] = []
    for country in sorted(COUNTRIES):
        candidates = stations_in(country, cache_dir)
        by_name: dict[str, list[tuple[float, float]]] = {}
        for cand in candidates:
            by_name.setdefault(cand.name, []).append((cand.latitude, cand.longitude))

        seen_towns: set[str] = set()
        # 1. Curated multi-terminus hubs and overrides first.
        for name, stations in MAIN_STATIONS.get(country, {}).items():
            town = places.find(name, country)
            if town is None or town.name != name:
                raise SystemExit(f"{name} is not a town name in the list ({country})")
            seen_towns.add(name)
            for station in stations:
                near = [point for point in by_name.get(station, []) if places.km(
                    town.latitude, town.longitude, *point) <= places.reach_km(town)]
                if len(near) != 1:
                    raise SystemExit(f"{station}: {len(near)} matches in {name} ({country})")
                rows.append([country, name, station, *near[0]])

        # 2. Automatic main-station selection for every other qualifying big town.
        for town in qualifying_towns(country):
            if town.name in seen_towns:
                continue
            town_names = spellings.get((country, town.name), (normalise(town.name),))
            chosen = pick_main_station(town, town_names, candidates)
            if chosen is not None:
                seen_towns.add(town.name)
                rows.append([country, town.name, chosen.name, chosen.latitude, chosen.longitude])
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Rebuild src/jobcu/data/stations.csv from GeoNames."
    )
    parser.add_argument("--cache", type=Path, default=None,
                        help="Optional directory to reuse downloaded GeoNames country archives.")
    args = parser.parse_args()
    if args.cache is not None:
        args.cache.mkdir(parents=True, exist_ok=True)
        rows = build_rows(args.cache)
    else:
        with tempfile.TemporaryDirectory() as folder:
            rows = build_rows(Path(folder))
    with TARGET.open("w", encoding="utf-8", newline="") as file:
        file.write("# Main railway stations. Coordinates from GeoNames (geonames.org), CC BY 4.0. "
                   "Built by tools/update_stations.py.\n")
        csv.writer(file, lineterminator="\n").writerows(rows)
    countries = sorted({row[0] for row in rows})
    towns = {(row[0], row[1]) for row in rows}
    print(f"{len(rows)} stations across {len(towns)} towns in {len(countries)} countries "
          f"in {TARGET}")


if __name__ == "__main__":
    main()
