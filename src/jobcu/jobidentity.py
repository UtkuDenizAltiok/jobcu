"""Conservative remembered-job identity: source IDs before potentially ambiguous names."""

import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from itertools import batched
from urllib.parse import parse_qsl, urlencode, urlsplit

from jobcu import applications
from jobcu import places as place_list
from jobcu.dedupe import SOURCE_KIND_RANK, JobGroup, normal_city, normal_company, normal_title

_NOISE_QUERY_PARAMS = frozenset({
    "fbclid", "gclid", "jobdbpvid", "l", "lang", "locale", "navigation", "offset",
    "ref", "sortingdirection", "sortingtype", "source", "tab",
})
_INDEX_PATH_WORDS = frozenset({
    "", "apply", "career", "careers", "de", "de-de", "en", "en-gb", "en-us", "job", "jobs",
    "join-us", "karriere", "openings", "opportunities", "search", "stellen", "stellenangebote",
    "uk", "vacancies", "vacancy",
})
# Trailing job-board eligibility tags ("- For German Resident Only", "(UK Residents Only)")
# that aggregators sometimes append to an existing vacancy's title.
_ELIGIBILITY_SUFFIX = re.compile(
    r"(?:\s*[-–—,/]\s*|\s*\(\s*)(?:for\s+)?(?:[a-zäöüß]{2,15}\s+){0,2}"
    r"(?:residents?|citizens?|nationals?|candidates?|applicants?)\s+only\s*\)?\s*$",
    re.I,
)


def copy_key(source: str, vacancy: str) -> str:
    return f"copy:{source}:{vacancy}"


def posting_url_key(url: str | None) -> str | None:
    """Canonical key for one direct/online vacancy page, ignoring tracking query parameters."""
    if not url:
        return None
    if (applications.search_link(url) or applications.blocked(url)
            or applications.uk_visitors_only(url) or applications.repeats_ads(url)
            or applications.opaque(url)):
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".").removeprefix("www.")
    if parts.scheme not in {"http", "https"} or not host:
        return None
    path = parts.path.rstrip("/")
    kept_params = sorted(
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _NOISE_QUERY_PARAMS and not k.lower().startswith("utm_")
    )
    meaningful = [w for w in path.lower().strip("/").split("/") if w not in _INDEX_PATH_WORDS]
    if not meaningful and not kept_params:
        return None
    query = urlencode(kept_params)
    canonical = f"{host}{path.lower()}" + (f"?{query}" if query else "")
    return f"url:{canonical}"


def _employer_vacancy(url: str | None) -> str | None:
    """A numbered vacancy page on a career site, not a shared company landing page."""
    if not url or (applications.middleman(url) and not applications.application_system(url)):
        return None
    key = posting_url_key(url)
    if not key:
        return None
    # Ignore digits in hosts and tracking parameters. Include opaque IDs in a vacancy
    # query or a long path segment, but never a fragment on a shared listing page.
    parts = urlsplit("https://" + key.removeprefix("url:"))
    if re.search(r"\d{5,}|[0-9a-f]{8}-[0-9a-f]{4}-|/(?:jobs?|openings?)/\d{3,}$"
                 r"|/[0-9a-f]{10,}$", parts.path):
        return key
    if any(name.lower() in {"jobid", "job_id", "vacancyid", "requisitionid", "gh_jid"}
           for name, _ in parse_qsl(parts.query)):
        return key
    return None


def url_keys(group: JobGroup) -> list[str]:
    """Vacancy URLs supplied by the employer, a board or the online posting check."""
    found: list[str] = []
    if group.link_from_web and (key := posting_url_key(group.link_from_web)):
        found.append(key)
    for copy in group.copies:
        if copy.source == "employer_page" and (key := posting_url_key(copy.url)):
            found.append(key)
        elif group.source_kinds.get(copy.source) == "employer":
            if key := _employer_vacancy(copy.employer_url) or _employer_vacancy(copy.url):
                found.append(key)
        elif (copy.employer_url
              and (not applications.middleman(copy.employer_url)
                   or applications.application_system(copy.employer_url))
              and (key := posting_url_key(copy.employer_url))):
            found.append(key)
    return list(dict.fromkeys(found))


def found_town(group: JobGroup) -> str | None:
    """The one town Jobcu found for a job itself, in the ad's text or online (relevance.py,
    jobplace.py). Several towns name no single workplace, so they identify nothing."""
    places = [*(group.place_from_text or []), *(group.place_from_web or [])]
    return places[0] if places and len({normal_city(place) for place in places}) == 1 else None


def fingerprints(group: JobGroup) -> list[tuple[str, str]]:
    entries = []
    # A job site that names no town ("Deutschland") or a neighbouring one hides a job Jobcu
    # showed before: two of search 19's cards were "new" although earlier searches had shown the
    # same employer's same title in the town Jobcu then found online. The found town is the
    # job's town too.
    found = found_town(group)
    for copy in group.copies:
        # The town the location names, whatever its wording: Flex's Cork job was remembered as
        # "Ireland, Cork" (its first word, "ireland") and came back from JSearch as "Cork", a
        # "new" job two days later (search 15).
        town = (place_list.locate(copy.location_text, copy.country, villages=False)
                if copy.country else None)
        # Older keys dropped non-ASCII dashes, joining adjacent words, and used the location's
        # first word. Keep their spelling as an alias so existing marks survive.
        for legacy in (False, True):
            company = normal_company(copy.company, legacy_dashes=legacy)
            title = normal_title(copy.title, legacy_dashes=legacy)
            if company and title:
                titles = [title]
                if not legacy:
                    trimmed = _ELIGIBILITY_SUFFIX.sub("", copy.title or "").strip()
                    clean_title = normal_title(trimmed)
                    if clean_title and clean_title != title:
                        titles.append(clean_title)
                cities = [normal_city(copy.location_text, legacy_dashes=legacy)]
                if town is not None:
                    cities.append(normal_city(town.name, legacy_dashes=legacy))
                if found and not legacy:
                    cities.append(normal_city(found))
                    named = (place_list.locate(found, copy.country, villages=False)
                             if copy.country else None)
                    if named is not None:
                        cities.append(normal_city(named.name))
                entries.extend((f"job:{company}|{t}|{city}", (copy.country or "").upper())
                               for t in titles for city in cities)
    return list(dict.fromkeys(entries))


# Locations that name no town. A job saved under one of them ("Deutschland") and the same
# employer's same specific title at a town are one vacancy when nothing else could be: Terepco's
# power-electronics ad was saved as "Großerkmannsdorf", then "Deutschland", and JSearch's late
# copy (dated 2026-10-28) came back as a third, "new" job two weeks after Jobcu first showed it.
PLACEHOLDER_TOWNS = frozenset({
    "", "deutschland", "germany", "uk", "united kingdom", "great britain", "england",
    "scotland", "wales", "northern ireland", "ireland", "remote", "home based", "hybrid",
    "europe", "europa", "bundesweit", "nationwide", "multiple locations", "various locations"})
# Fewer words than this ("Hardwareentwickler (m/w/d)") are titles one employer or agency uses
# for many different vacancies, so a town-less copy cannot pick one of them.
SPECIFIC_TITLE_WORDS = 3


def _relaxed_prefixes(group: JobGroup) -> list[tuple[str, str]]:
    """Each copy's specific employer-and-title key prefix and its own town."""
    found = []
    for copy in group.copies:
        company, title = normal_company(copy.company), normal_title(copy.title)
        if company and len(title.split()) >= SPECIFIC_TITLE_WORDS:
            found.append((f"job:{company}|{title}|", normal_city(copy.location_text)))
    return list(dict.fromkeys(found))


def identity_keys(group: JobGroup) -> list[str]:
    copies = [copy_key(c.source, c.source_job_id) for c in group.copies if c.source_job_id]
    names = [key for key, _ in fingerprints(group)]
    return list(dict.fromkeys([*copies, *url_keys(group), *names]))


def rows(conn: sqlite3.Connection, query: str, values: Iterable) -> Iterator[sqlite3.Row]:
    """Bounded, parameterized lookups, including lower SQLite limits on another device."""
    size = min(900, conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER))
    for batch in batched(dict.fromkeys(values), size, strict=False):
        yield from conn.execute(query.format(",".join("?" * len(batch))), batch)


def aliases(conn: sqlite3.Connection) -> dict[int, int]:
    """Only proven historical copy links, stored flat so lookups cannot form cycles."""
    return dict(conn.execute("SELECT job_id, canonical_id FROM job_aliases"))


def family_ids(ids: Iterable[int], linked: dict[int, int]) -> set[int]:
    roots = {linked.get(job_id, job_id) for job_id in ids}
    return roots | {job_id for job_id, root in linked.items() if root in roots}


class IdentityIndex:
    """One transaction's relevant keys; registering a group updates later batch matches."""

    def __init__(self):
        self.copies: dict[str, int] = {}
        self.urls: dict[str, int] = {}
        self.names: dict[str, set[int]] = defaultdict(set)
        self.sources: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self.countries: dict[int, set[str]] = defaultdict(set)
        self.ambiguous_names: dict[int, set[str]] = defaultdict(set)
        self.entries: dict[int, list[tuple[str, str]]] = {}
        self.linked: dict[int, int] = {}
        # Remembered jobs that each have this group's employer, title and town, when more than
        # one does: none is chosen, but the job was there before.
        self.repeats: dict[int, set[int]] = {}

    def name_entries(self, group: JobGroup) -> list[tuple[str, str]]:
        if id(group) not in self.entries:
            self.entries[id(group)] = fingerprints(group)
        return self.entries[id(group)]

    def _batch_ambiguity(self, groups: list[JobGroup]) -> None:
        owners = defaultdict(lambda: defaultdict(set))
        for group in groups:
            for key, country in self.name_entries(group):
                owners[key][country].add(id(group))
        for key, countries in owners.items():
            all_owners = set().union(*countries.values())
            unknown = countries.get("", set())
            for country, group_ids in countries.items():
                matches = group_ids | unknown if country else all_owners
                if len(matches) > 1:
                    for group_id in group_ids:
                        self.ambiguous_names[group_id].add(key)

    @classmethod
    def load(cls, conn: sqlite3.Connection, groups: list[JobGroup]) -> "IdentityIndex":
        index = cls()
        index.linked = aliases(conn)
        keys = [copy_key(c.source, c.source_job_id) for g in groups for c in g.copies
                if c.source_job_id]
        for row in rows(conn, "SELECT key, job_id FROM job_keys WHERE key IN ({})", keys):
            index._add_copy(row["key"], row["job_id"])
        # Returning known copies needs no name search or historical-metadata load.
        uncertain = [group for group in groups if index._fast_id(group) is None]
        if not uncertain:
            return index
        uncertain_urls = [key for group in uncertain for key in url_keys(group)]
        if uncertain_urls:
            for row in rows(conn, "SELECT key, job_id FROM job_keys WHERE key IN ({})",
                            uncertain_urls):
                index._add_url(row["key"], row["job_id"])
        index._batch_ambiguity(groups)
        names = [key for group in uncertain for key, _ in index.name_entries(group)]
        for row in rows(conn, "SELECT key, job_id, country FROM job_fingerprints "
                             "WHERE key IN ({})", names):
            index._add_name(row["key"], row["job_id"], row["country"])
        for prefix in {prefix for group in uncertain for prefix, _ in _relaxed_prefixes(group)}:
            for row in conn.execute(  # a key range, so the primary-key index serves it
                    "SELECT key, job_id, country FROM job_fingerprints WHERE key >= ? AND key < ?",
                    (prefix, prefix + "\U0010ffff")):
                index._add_name(row["key"], row["job_id"], row["country"])
                names.append(row["key"])
        candidates = {index.copies[key] for group in uncertain for copy in group.copies
                      if copy.source_job_id and (key := copy_key(copy.source, copy.source_job_id))
                      in index.copies}
        candidates.update(index.urls[key] for group in uncertain for key in url_keys(group)
                          if key in index.urls)
        candidates.update(job_id for key in names for job_id in index.names[key])
        candidates = family_ids(candidates, index.linked)
        for row in rows(conn, "SELECT key, job_id FROM job_keys WHERE job_id IN ({}) "
                             "AND key LIKE 'copy:%'", candidates):
            index._add_copy(row["key"], row["job_id"])
        for row in rows(conn, "SELECT key, job_id, country FROM job_fingerprints "
                             "WHERE job_id IN ({})", candidates):
            index._add_name(row["key"], row["job_id"], row["country"])
        legacy = [job_id for job_id in candidates if not index.countries[job_id]]
        for row in rows(conn, "SELECT job_id, card_json FROM job_cards WHERE job_id IN ({})",
                        legacy):
            try:
                country = json.loads(row["card_json"]).get("country")
            except (ValueError, AttributeError):
                continue
            if isinstance(country, str) and country:
                root = index.linked.get(row["job_id"], row["job_id"])
                index.countries[root].add(country.upper())
        return index

    def _add_copy(self, key: str, job_id: int) -> None:
        job_id = self.linked.get(job_id, job_id)
        self.copies.setdefault(key, job_id)
        _, source, vacancy = key.split(":", 2)
        if vacancy:
            self.sources[job_id][source].add(vacancy)

    def _add_url(self, key: str, job_id: int) -> None:
        job_id = self.linked.get(job_id, job_id)
        self.urls.setdefault(key, job_id)

    def _add_name(self, key: str, job_id: int, country: str) -> None:
        job_id = self.linked.get(job_id, job_id)
        self.names[key].add(job_id)
        if country:
            self.countries[job_id].add(country)

    def _ordered_copies(self, group: JobGroup):
        return sorted(group.copies, key=lambda c: (
            SOURCE_KIND_RANK.get(group.source_kinds.get(c.source, "aggregator"), 3),
            not c.description_is_complete,
        ))

    def _fast_id(self, group: JobGroup) -> int | None:
        if any(c.source_job_id and group.source_kinds.get(c.source) == "employer"
               and copy_key(c.source, c.source_job_id) not in self.copies for c in group.copies):
            return None
        return next((self.copies[key] for c in self._ordered_copies(group)
                     if c.source_job_id and (key := copy_key(c.source, c.source_job_id))
                     in self.copies), None)

    def _compatible(self, group: JobGroup, job_id: int, *, check_country: bool = False) -> bool:
        employer_ids: dict[str, set[str]] = defaultdict(set)
        for copy in group.copies:
            if copy.source_job_id and group.source_kinds.get(copy.source) == "employer":
                employer_ids[copy.source].add(copy.source_job_id)
        for source, vacancies in employer_ids.items():
            stored = self.sources[job_id].get(source)
            if stored and not vacancies.issubset(stored):
                # The verifier's ID is the page URL, not a requisition number. Two
                # tracking variants must not veto an otherwise exact vacancy match.
                if source == "employer_page":
                    known = {posting_url_key(url) for url in stored}
                    incoming = {posting_url_key(url) for url in vacancies}
                    if None not in incoming and incoming <= known:
                        continue
                return False
        countries = {c.country.upper() for c in group.copies if c.country}
        if check_country and countries and self.countries[job_id] and not (
                countries & self.countries[job_id]):
            return False
        return True

    def resolve(self, group: JobGroup) -> int | None:
        if (known := self._fast_id(group)) is not None:
            return known
        for copy in self._ordered_copies(group):
            job_id = self.copies.get(copy_key(copy.source, copy.source_job_id))
            if copy.source_job_id and job_id is not None and self._compatible(group, job_id):
                return job_id
        for key in url_keys(group):
            job_id = self.urls.get(key)
            if job_id is not None and self._compatible(group, job_id, check_country=True):
                return job_id
        candidates = {job_id for key, _ in self.name_entries(group)
                      if key not in self.ambiguous_names[id(group)] for job_id in self.names[key]
                      if self._compatible(group, job_id, check_country=True)}
        # A title/employer/town match is insufficient when several vacancies share it.
        if len(candidates) > 1:
            self.repeats[id(group)] = candidates
            return None
        if candidates:
            return next(iter(candidates))
        return self._placeholder_town_match(group)

    def _placeholder_town_match(self, group: JobGroup) -> int | None:
        """The one known job with this employer and specific title where one side names no
        town (PLACEHOLDER_TOWNS); two different towns stay two vacancies."""
        candidates = set()
        for prefix, town in _relaxed_prefixes(group):
            for key, job_ids in self.names.items():
                if not key.startswith(prefix) or key in self.ambiguous_names[id(group)]:
                    continue
                if town in PLACEHOLDER_TOWNS or key[len(prefix):] in PLACEHOLDER_TOWNS:
                    candidates.update(job_id for job_id in job_ids
                                      if self._compatible(group, job_id, check_country=True))
        return next(iter(candidates)) if len(candidates) == 1 else None

    def register(self, group: JobGroup, job_id: int) -> None:
        for copy in group.copies:
            if copy.source_job_id:
                key = copy_key(copy.source, copy.source_job_id)
                owner = self.copies.get(key, job_id)
                self._add_copy(key, owner)
        for key in url_keys(group):
            owner = self.urls.get(key, job_id)
            self._add_url(key, owner)
        for key, country in self.name_entries(group):
            self._add_name(key, job_id, country)
