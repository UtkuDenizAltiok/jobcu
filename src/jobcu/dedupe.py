"""Duplicates and the main link.

- One card per real job, even when it's posted in several places.
- Copies match on normalised company, job title and location; when both copies carry a
  full ad, similar descriptions also confirm a match.
- Different vacancy IDs from the same employer source remain separate, even through a
  board copy that resembles both. Missing IDs never establish an exact match. Listings a
  career site itself gives one vacancy number (one job listed once per language) are one job.
- Ads from staffing agencies that hide the employer are tagged "possible duplicate"
  instead of being merged, because they may or may not be the same job.
- A company written with and without its spaces ("riedelcommunications", a career site's
  address that FreeHire gives as the name) is one company.
- The same ad under a shorter and a longer employer name ("Acme" and "Acme Robotics GmbH
  Leeds") is one job when place and title agree and the texts match: two full ads alike, or one
  a job site's summary of the other.
- Texts read after the first comparison can still join two jobs (`same_jobs`): an agency's ad
  arrives from one site without its text, so only the full ads show it is the other site's ad.
- One ad posted for several towns stays one card per town, each naming the others
  (`same_ad_elsewhere`): the places differ, and so may the person's conditions about them.
- One employer's complete ad posted under several titles (a recruiter's "Hardware Engineer",
  "Hardwareentwickler" and "Elektronik-Ingenieur", search 8) is one job when the texts are
  practically identical and the titles agree on level and reference numbers.
- The main link prefers the employer's own page, then LinkedIn, then job boards, then
  aggregators. The other copies become "Also on".
"""

import math
import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime

from rapidfuzz import fuzz

from jobcu import places as place_list
from jobcu.freshness import earliest_possible
from jobcu.placenames import countries_in
from jobcu.sources.base import FoundJob

TITLE_MATCH = 90
TITLE_MATCH_WITH_TEXT = 85
TEXT_MATCH = 0.8
AGENCY_TEXT_MATCH = 0.5
# Two summaries count as one job only when nearly the same, and long enough to tell.
SUMMARY_TEXT_MATCH = 0.9
SUMMARY_SHINGLES = 40
# A verbatim ad republished under a job-board syndicator's own label rather than the employer's.
SYNDICATOR_TEXT_MATCH = 0.95
# A complete ad under another title: practically the same text, and a whole ad, not a stub.
RETITLED_TEXT_MATCH = 0.97
RETITLED_SHINGLES = 200
NEARBY_KM = 30

SOURCE_KIND_RANK = {"employer": 0, "linkedin": 1, "job_board": 2, "aggregator": 3}

_LEGAL_FORMS = re.compile(
    r"\b(gmbh|mbh|ag|se|kg|kgaa|ohg|ug|co|e\.?\s?v|ltd|limited|plc|llp|inc|llc|corp|corporation"
    r"|company|bv|b\.v|nv|n\.v|sa|s\.a|sas|sarl|spa|s\.p\.a|srl|s\.r\.l|ab|as|a/s|asa|oy|oyj"
    r"|aps|sp\.?\s?z\.?\s?o\.?\s?o|holding|group|gruppe|deutschland|germany|uk|ireland)\b\.?"
)
_GENDER_MARKERS = re.compile(
    r"\((?:[mwdfxi]\s*/\s*){1,3}[mwdfxi]\)|\b(?:[mwdfx]/){2}[mwdfx]\b|\(all genders?\)"
    r"|\(gn\)|\*in\b|/in\b",
    re.IGNORECASE,
)
_SLASHLESS_GENDER = re.compile(r"\(([mwdfxi]{3,4})\)", re.IGNORECASE)
# Words in company names that usually mean a staffing or recruitment agency.
_AGENCY_WORDS = re.compile(
    r"recruit|staffing|personal(?:service|dienst|leasing|beratung| gmbh|\b)|personnel|zeitarbeit"
    r"|arbeitnehmerüberlassung|headhunt|talent|resourc|consult|search partners|placement"
    r"|\b(?:ferchau|brunel|hays|akkodis|randstad|adecco|manpower|gulp|orizon|expertum|amadeus fire"
    r"|dis ag|jobvector|avantgarde experts|michael page|page personnel|robert half|kelly services"
    r"|harvey nash|nigel frank|computer futures|jonathan lee|matchtech|gi group"
    r"|synergie|start people|tempo-team)\b",
    re.IGNORECASE,
)

# Words that make two otherwise similar titles different jobs.
_LEVEL_WORDS = re.compile(
    r"\b(senior|sr|junior|jr|lead|principal|staff|head|chief|director|manager|intern|internship"
    r"|trainee|graduate|werkstudent|werkstudentin|praktikant|praktikum|abschlussarbeit|thesis"
    r"|leiter|leitung|teamleiter|apprentice|ausbildung)\b"
)


_REFERENCE_NUMBERS = re.compile(r"\b\d{3,}\b")
# Leading numeric/alphanumeric entity code some job boards prepend ("6164 Acme Diagnostics",
# "517z Example Health"): matched only inside the evidence-backed company-variant join.
_LEADING_COMPANY_CODE = re.compile(r"^\d{3,}[a-z]?$")
# Career-portal subdomain prefixes some feeds emit as the company name ("career-acme",
# "aktuelle-jobs-acme", "ausbildung-acme"): matched only inside the evidence-backed join below.
_CAREER_PREFIX_WORDS = frozenset({
    "aktuelle", "ausbildung", "bewerbung", "career", "careers", "job", "jobs", "karriere",
    "recruiting", "stellen", "vacancies",
})
# Company labels emitted by job-board syndication feeds rather than the hiring employer or a
# staffing agency ("Example Jobline ZR", "Regional Stellenmarkt"): matched only inside the
# verbatim cross-company join below, and ranked behind real employer/agency names on a card.
_SYNDICATOR_COMPANY = re.compile(
    r"\b(?:job\s*line|job\s*board|job\s*site|job\s*portal|job\s*bank|job\s*search|"
    r"career\s*site|stellenportal|stellenmarkt|stellenb[oö]rse|jobboerse|jobb[oö]rse)\b",
    re.IGNORECASE,
)
_SUBTITLE_STOPWORDS = frozenset({
    "a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with",
    "am", "das", "der", "die", "fuer", "fur", "im", "mit", "und",
})
_IN_PLACE_SUFFIX = re.compile(r"^(.+?)\s+in\s+([^()]+)$", re.IGNORECASE)
_AD_PREFIX = re.compile(r"^(?:wir\s+suchen|gesucht|we\s+are\s+hiring|wanted)\s*:?\s+", re.I)
_AD_SUFFIX = re.compile(
    r"(?:\.\s+job\s+in\s+\S.*|\s*[-–—]\s*in\s+\d+\s+minuten\b.*|\s+(?:gesucht|wanted)\s*[!.]?)$",
    re.I,
)


def title_similarity(a: str, b: str) -> float:
    """0–100. Titles at a different level ("Senior") or with different reference numbers
    never count as the same job."""
    if set(_LEVEL_WORDS.findall(a)) != set(_LEVEL_WORDS.findall(b)):
        return 0.0
    if set(_REFERENCE_NUMBERS.findall(a)) != set(_REFERENCE_NUMBERS.findall(b)):
        return 0.0
    # Every word needs a close partner in the other title: this allows typos ("Desig") but not
    # different words that look alike ("Elektronik" and "Elektrotechnik").
    words_a, words_b = set(a.split()), set(b.split())
    for one, other in ((words_a, words_b), (words_b, words_a)):
        for word in one:
            if not any(fuzz.ratio(word, candidate) >= 90 for candidate in other):
                return 0.0
    return fuzz.token_sort_ratio(a, b)


# English and local names of big cities, so "Munich" and "München" count as one place.
_CITY_ALIASES = {
    "munchen": "munich", "koln": "cologne", "nurnberg": "nuremberg", "wien": "vienna",
    "zurich": "zurich", "geneve": "geneva", "bruxelles": "brussels", "brussel": "brussels",
    "lisboa": "lisbon", "praha": "prague", "warszawa": "warsaw", "roma": "rome",
    "milano": "milan", "kobenhavn": "copenhagen", "goteborg": "gothenburg",
    "den haag": "the hague", "hannover": "hanover", "frankfurt am main": "frankfurt",
    "lunenburg": "luneburg", "lueneburg": "luneburg", "brunswick": "braunschweig",
    "baile atha cliath": "dublin", "corcaigh": "cork", "luimneach": "limerick",
    "gaillimh": "galway",
}


def fold(text: str | None, *, legacy_dashes: bool = False) -> str:
    """Lower case, without accents or punctuation."""
    if not text:
        return ""
    # Non-ASCII dashes must separate words before ASCII folding discards them.
    # Otherwise "patient‑care" becomes "patientcare" and misses "patient care".
    if not legacy_dashes:
        text = "".join(" " if unicodedata.category(c) == "Pd" else c for c in text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9/ ]+", " ", text.lower())
    return " ".join(text.split())


def normal_company(name: str | None, *, legacy_dashes: bool = False) -> str:
    # A bracket names a career site or a country ("Rolls-Royce (professional)", "Acme (UK)").
    name = re.sub(r"\([^)]*\)", " ", name or "")
    return " ".join(_LEGAL_FORMS.sub(
        " ", fold(name, legacy_dashes=legacy_dashes).replace("&", " ")).split())


def _strip_slashless_gender(title: str) -> str:
    def drop(match: re.Match) -> str:
        letters = set(match.group(1).lower())
        if "m" in letters and ({"w", "f"} & letters) and ({"d", "x"} & letters):
            return " "
        return match.group(0)

    return _SLASHLESS_GENDER.sub(drop, title)


def normal_title(title: str | None, *, legacy_dashes: bool = False) -> str:
    cleaned = _strip_slashless_gender(_GENDER_MARKERS.sub(" ", title or ""))
    return fold(cleaned, legacy_dashes=legacy_dashes)


def _has_career_prefix(company: str | None) -> bool:
    words = normal_company(company).split()
    return len(words) > 1 and words[0] in _CAREER_PREFIX_WORDS


def _is_syndicator_company(company: str | None) -> bool:
    return bool(company and _SYNDICATOR_COMPANY.search(company))


def normal_city(location: str | None, *, legacy_dashes: bool = False) -> str:
    first = fold(place_list.without_more_places(location).split(",")[0],
                 legacy_dashes=legacy_dashes)
    return _CITY_ALIASES.get(first, first)


def _title_context(job: FoundJob) -> tuple[str, place_list.Town | None]:
    """Remove non-role decorations only for evidence-backed comparison, not saved keys.

    A role's specialism, level and reference numbers stay intact. A place suffix (" in Leeds",
    after a dash, or after a trailing comma) also supplies a missing town, so two explicitly
    different workplaces cannot collapse.
    """
    title = _AD_SUFFIX.sub("", _AD_PREFIX.sub("", job.title.strip()))
    inferred = None
    listed = place_list.locate(job.location_text, job.country) if job.country else None
    if job.country and (in_match := _IN_PLACE_SUFFIX.match(title)):
        head, tail = in_match.group(1).strip(), in_match.group(2).strip()
        named = re.sub(r"\s*\([^)]*\)\s*$", "", tail)
        first_part = named.split(",")[0].strip()
        town = place_list.locate(first_part, job.country, villages=False) if first_part else None
        if (head and town and normal_city(first_part) == normal_city(town.name)
                and (listed is None or place_list.distance_km(town, listed) <= NEARBY_KM)):
            inferred, title = town, head
    parts = re.split(r"\s+[–—-]\s+", title)
    if inferred is None and len(parts) > 1:
        suffix = parts[-1].strip()
        if normal_company(suffix) == normal_company(job.company) and job.company:
            title = " - ".join(parts[:-1])
        elif job.country:
            named = re.sub(r"\s*\([^)]*\)\s*$", "", suffix)
            # What follows a dash in a title is often no place ("Engineer - Bank").
            town = place_list.locate(named, job.country, villages=False)
            if town and (listed is None or place_list.distance_km(town, listed) <= NEARBY_KM):
                inferred, title = town, " - ".join(parts[:-1])
    if inferred is None and job.country and "," in title:
        head, _, tail = title.rpartition(",")
        named = re.sub(r"\s*\([^)]*\)\s*$", "", tail.strip())
        if head.strip() and named:
            town = place_list.locate(named, job.country, villages=False)
            if town and (listed is None or place_list.distance_km(town, listed) <= NEARBY_KM):
                inferred, title = town, head.strip()
    return normal_title(title), inferred


def is_agency(company: str | None) -> bool:
    return bool(company and _AGENCY_WORDS.search(company))


@dataclass
class JobGroup:
    """One real job, with all the copies found of it."""

    copies: list[FoundJob]
    possible_duplicate_of: int | None = None  # index of the group this may repeat
    source_kinds: dict[str, str] = field(default_factory=dict)
    # Where the ad's own text says the job is, when no job site gave a town (relevance.py):
    # None until the quick relevance check has read it, [] when the text names no town.
    place_from_text: list[str] | None = None
    # Where the ad says the job is, found online by the person's AI when nothing else said
    # (jobplace.py): None until looked up, [] when not found.
    place_from_web: list[str] | None = None
    # The page where the vacancy is open, found online when none of its links can take the
    # person's application (livepostings.py): None until looked up, "" when not found.
    link_from_web: str | None = None
    # The ad found online places the job in another country than its sources listed (jobplace.py):
    # {"country": two-letter code, "towns": as the notes write them}. Adzuna's UK list carried 28
    # jobs in the US, Canada and Australia as "UK" in search 22.
    found_elsewhere: dict | None = None
    # One workplace of a job that names several (travel.job_sites): the checks about places look
    # at that town alone. Set only on those temporary views, never saved with a search.
    site: str | None = None
    # A summary's own URL and the full-ad research agree on a town different from the feed's.
    # This calls the journey into question without choosing either workplace.
    other_workplace: str | None = None

    @property
    def main(self) -> FoundJob:
        return min(
            self.copies,
            key=lambda c: (
                SOURCE_KIND_RANK.get(self.source_kinds.get(c.source, "aggregator"), 3),
                _is_syndicator_company(c.company),
                not c.description_is_complete,
                _has_career_prefix(c.company),
            ),
        )

    @property
    def best_description_copy(self) -> FoundJob:
        def evidence_rank(copy):
            text = (copy.description or "").strip()
            complete = bool(copy.description_is_complete and text)
            original = self.source_kinds.get(copy.source) == "employer"
            # Extra board boilerplate must not outrank the employer's own requirements.
            # An incomplete/empty original still yields to usable complete source text.
            return complete, complete and original, len(text)

        return max(self.copies, key=evidence_rank)

    @property
    def earliest_copy(self) -> FoundJob | None:
        dated = [(earliest_possible(c.posted_at, c.date_precision), c) for c in self.copies]
        dated = [(when, c) for when, c in dated if when is not None]
        return min(dated, key=lambda pair: pair[0])[1] if dated else None

    @property
    def posted_at(self) -> datetime | None:
        copy = self.earliest_copy
        return copy.posted_at if copy else None

    @property
    def closes_at(self) -> datetime | None:
        """When applications close. Copies may differ (an extended deadline): the latest one
        counts, so a job is never treated as closed while one of its ads is still open."""
        dates = [c.closes_at for c in self.copies if c.closes_at]
        return max(dates) if dates else None

    @property
    def date_precision(self) -> str:
        copy = self.earliest_copy
        return copy.date_precision if copy else "unknown"


def _vacancy(job: FoundJob) -> str:
    """The vacancy a listing stands for: its own number, or the vacancy its career site says
    it belongs to when the site lists one job once per language (`source_context`)."""
    return job.source_context.get("requisition") or job.source_job_id


def group_duplicates(jobs: list[FoundJob], source_kinds: dict[str, str]) -> list[JobGroup]:
    parent = list(range(len(jobs)))
    sizes = [1] * len(jobs)
    employer_ids = [{job.source: _vacancy(job)}
                    if job.source_job_id and source_kinds.get(job.source) == "employer" else {}
                    for job in jobs]
    complete_texts = [{job.description} if job.description_is_complete else set() for job in jobs]
    text_cache: dict[str, set[str]] = {}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int, *, exact: bool = False) -> None:
        a, b = find(a), find(b)
        if a == b or any(source in employer_ids[b] and employer_ids[b][source] != vacancy
                         for source, vacancy in employer_ids[a].items()):
            return
        if not exact and any(
                left != right and _text_similarity(left, right, text_cache) < TEXT_MATCH
                for left in complete_texts[a] for right in complete_texts[b]):
            return
        if sizes[a] > sizes[b]:
            a, b = b, a
        parent[a] = b
        sizes[b] += sizes[a]
        employer_ids[b].update(employer_ids[a])
        complete_texts[b].update(complete_texts[a])
        employer_ids[a].clear()
        complete_texts[a].clear()

    companies = same_company_spacing([normal_company(j.company) for j in jobs])
    contexts = [_title_context(j) for j in jobs]
    titles = [title for title, _ in contexts]
    decorated = [title != normal_title(j.title)
                 for j, (title, _) in zip(jobs, contexts, strict=True)]
    cities = [_town_part(j.location_text, j.country) for j in jobs]
    towns = [(place_list.locate(j.location_text, j.country) if j.country else None) or inferred
             for j, (_, inferred) in zip(jobs, contexts, strict=True)]
    regions = [
        place_list.find_region(j.location_text.split(",")[0].strip(), j.country)
        if town is None and j.location_text else None
        for j, town in zip(jobs, towns, strict=True)
    ]
    cities = [town.name if not city and town else city
              for city, town in zip(cities, towns, strict=True)]

    # The same ad from the same source is always one job: by the source's own ID, and by its link
    # with the same title and company, since a source can give one ad two IDs (JSearch listed one
    # Jooble ad twice in search 22, an agency's 249-character summary, so the text rule couldn't
    # join them).
    by_source_id: dict[tuple[str, str], int] = {}
    by_link: dict[tuple[str, str, str], int] = {}
    for i, job in enumerate(jobs):
        if job.source_job_id:
            key = (job.source, _vacancy(job))
            if key in by_source_id:
                union(i, by_source_id[key], exact=True)
            else:
                by_source_id[key] = i
        if job.url:
            link = (job.source, job.url.strip(), normal_title(job.title),
                    normal_company(job.company))
            if link in by_link:
                union(i, by_link[link], exact=True)
            else:
                by_link[link] = i

    # Compare jobs of the same company only, which keeps this fast.
    by_company: dict[str, list[int]] = {}
    for i, company in enumerate(companies):
        if company:
            by_company.setdefault(company, []).append(i)
    for members in by_company.values():
        for n, a in enumerate(members):
            for b in members[n + 1 :]:
                if find(a) == find(b):
                    continue
                if not _same_place(jobs[a], jobs[b], cities[a], cities[b], towns[a], towns[b],
                                   regions[a], regions[b]) \
                        and not _same_ad_listed_apart(jobs[a], jobs[b], text_cache):
                    continue
                title_score = title_similarity(titles[a], titles[b])
                same_raw_title = normal_title(jobs[a].title) == normal_title(jobs[b].title)
                if ((decorated[a] or decorated[b])
                        and not (same_raw_title and not is_agency(jobs[a].company))
                        and not (_both_full_and_similar(
                                     jobs[a], jobs[b], TEXT_MATCH, text_cache)
                                 or _summary_of(jobs[a], jobs[b], text_cache))):
                    continue
                if is_agency(jobs[a].company):
                    # Agencies post near-identical ads for different clients: the text must match.
                    if (title_score >= TITLE_MATCH and (
                            _both_full_and_similar(jobs[a], jobs[b], TEXT_MATCH, text_cache)
                            or _summary_of(jobs[a], jobs[b], text_cache))) or (
                            _same_ad_level_omitted(
                                jobs[a], jobs[b], titles[a], titles[b], text_cache)) or (
                            _same_ad_subtitled(
                                jobs[a], jobs[b], titles[a], titles[b], text_cache)):
                        union(a, b)
                elif title_score >= TITLE_MATCH:
                    union(a, b)
                elif title_score >= TITLE_MATCH_WITH_TEXT and _both_full_and_similar(
                    jobs[a], jobs[b], TEXT_MATCH, text_cache
                ):
                    union(a, b)
                elif _same_ad_retitled(jobs[a], jobs[b], titles[a], titles[b], text_cache):
                    union(a, b)
                elif _same_ad_level_omitted(jobs[a], jobs[b], titles[a], titles[b], text_cache):
                    union(a, b)
                elif _same_ad_subtitled(jobs[a], jobs[b], titles[a], titles[b], text_cache):
                    union(a, b)

    # One ad can carry a parent name on one site and a division, branch or legal name on
    # another ("Cirrus" and "Cirrus Logic", "Akkodis" and "Akkodis Germany Tech Experts": eight
    # pairs of cards in one search), or a career-portal subdomain prefix ("aktuelle-jobs-acme",
    # "ausbildung-acme"). A shared start of the name alone proves nothing: require the same role
    # and place and matching ad text, preserving employer requisition and complete-text guards.
    career_roots: dict[str, list[int]] = {}
    for company, members in by_company.items():
        words = company.split()
        stripped = words
        while len(stripped) > 1 and stripped[0] in _CAREER_PREFIX_WORDS:
            stripped = stripped[1:]
        if len(stripped) < len(words):
            for end in range(1, len(stripped) + 1):
                career_roots.setdefault(" ".join(stripped[:end]), []).extend(members)
    for company, members in by_company.items():
        words = company.split()
        parents = [" ".join(words[:end]) for end in range(1, len(words))]
        if len(words) >= 2 and _LEADING_COMPANY_CODE.fullmatch(words[0]):
            # Also match a copy whose job board prepended an internal entity/client code
            # ("6164 Acme Diagnostics" -> "acme diagnostics" / "acme"), still requiring the
            # same place, title and ad text below.
            parents.extend(" ".join(words[1:end]) for end in range(2, len(words) + 1))
        stripped = words
        while len(stripped) > 1 and stripped[0] in _CAREER_PREFIX_WORDS:
            stripped = stripped[1:]
        if len(stripped) < len(words):
            parents.extend(" ".join(stripped[:end]) for end in range(1, len(stripped) + 1))
        for parent_name in dict.fromkeys(parents):
            parent_members = [
                *by_company.get(parent_name, []),
                *career_roots.get(parent_name, []),
            ]
            for a in members:
                for b in parent_members:
                    if (find(a) != find(b)
                            and _same_place(jobs[a], jobs[b], cities[a], cities[b],
                                            towns[a], towns[b], regions[a], regions[b])
                            and title_similarity(titles[a], titles[b]) >= TITLE_MATCH
                            and (_both_full_and_similar(jobs[a], jobs[b], TEXT_MATCH, text_cache)
                                 or _summary_of(jobs[a], jobs[b], text_cache))):
                        union(a, b)

    # Also join company-name variants sharing the same leading brand word where one name omits
    # middle words present in the other ("Northstar Recruitment" vs "Northstar Embedded
    # Recruitment Solutions Ltd"), still requiring same place, title and matching ad text.
    by_first_word: dict[str, list[tuple[frozenset[str], list[int]]]] = {}
    for company, members in by_company.items():
        words = company.split()
        if len(words) >= 2:
            by_first_word.setdefault(words[0], []).append((frozenset(words), members))
    for variants in by_first_word.values():
        if len(variants) < 2:
            continue
        for idx_a, (words_a, members_a) in enumerate(variants):
            for words_b, members_b in variants[idx_a + 1:]:
                if not (words_a < words_b or words_b < words_a):
                    continue
                for a in members_a:
                    for b in members_b:
                        if (find(a) != find(b)
                                and _same_place(jobs[a], jobs[b], cities[a], cities[b],
                                                towns[a], towns[b], regions[a], regions[b])
                                and title_similarity(titles[a], titles[b]) >= TITLE_MATCH
                                and (_both_full_and_similar(jobs[a], jobs[b], TEXT_MATCH,
                                                            text_cache)
                                     or _summary_of(jobs[a], jobs[b], text_cache))):
                            union(a, b)

    # Join verbatim syndicated copies whose feed wrote a job-board label in the company field
    # ("Example Jobline ZR") instead of the hiring employer or agency, preserving agency-vs-
    # employer flagging for real staffing agencies.
    syndicators = [_is_syndicator_company(j.company) for j in jobs]
    if any(syndicators):
        by_country_title: dict[tuple[str | None, str], list[int]] = {}
        for i, title in enumerate(titles):
            if title:
                by_country_title.setdefault((jobs[i].country, title), []).append(i)
        for members in by_country_title.values():
            if len(members) < 2 or not any(syndicators[i] for i in members):
                continue
            for n, a in enumerate(members):
                for b in members[n + 1:]:
                    if (find(a) != find(b)
                            and (syndicators[a] or syndicators[b])
                            and _same_place(jobs[a], jobs[b], cities[a], cities[b],
                                            towns[a], towns[b], regions[a], regions[b])
                            and title_similarity(titles[a], titles[b]) >= TITLE_MATCH
                            and min(
                                len(_prepared_shingles(jobs[a].description, text_cache)),
                                len(_prepared_shingles(jobs[b].description, text_cache)),
                            ) >= SUMMARY_SHINGLES
                            and _text_similarity(jobs[a].description, jobs[b].description,
                                                 text_cache) >= SYNDICATOR_TEXT_MATCH):
                        union(a, b)

    grouped: dict[int, list[int]] = {}
    for i in range(len(jobs)):
        grouped.setdefault(find(i), []).append(i)
    groups = [JobGroup([jobs[i] for i in members], source_kinds=source_kinds)
              for members in grouped.values()]
    _tag_agency_repeats(groups, text_cache)
    return groups


def same_jobs(groups: list[JobGroup], indexes: list[int]) -> dict[int, int]:
    """The groups among `indexes` that the duplicate rules take for one job now, each mapped to
    the first of them in `indexes`. The first comparison runs on what the job sites' lists
    gave; full ads read later can show that two of its jobs are one (an agency's ad needs
    matching text, and one site lists it without any)."""
    if not indexes:
        return {}
    position = {index: n for n, index in enumerate(indexes)}
    leader = {index: index for index in indexes}

    def find(index: int) -> int:
        while leader[index] != index:
            leader[index] = leader[leader[index]]
            index = leader[index]
        return index

    # Use a single resolved workplace from the ad text or web lookup when comparing copies so two
    # listings tagged with nearby villages >20 km apart merge once both resolve to the same town.
    owner: dict[int, int] = {}
    copies: list[FoundJob] = []
    for index in indexes:
        group = groups[index]
        resolved = group.place_from_text or group.place_from_web or []
        place = resolved[0] if len(resolved) == 1 else None
        for copy in group.copies:
            proxy = (replace(copy, location_text=place, latitude=None, longitude=None)
                     if place else copy)
            owner[id(proxy)] = index
            copies.append(proxy)
    for group in group_duplicates(copies, groups[indexes[0]].source_kinds):
        owners = sorted({find(owner[id(copy)]) for copy in group.copies}, key=position.get)
        for other in owners[1:]:
            leader[other] = owners[0]
    return {index: find(index) for index in indexes if find(index) != index}


def same_ad_elsewhere(groups: list[JobGroup], indexes: list[int]) -> dict[int, list[int]]:
    """For each of these jobs, the others that are the same poster's same ad for another place
    (one graduate programme listed for two cities, a recruiter's ad for four towns: nine pairs
    among 251 cards of one search). Agencies reuse a template for different roles, so the texts
    must be practically identical, not merely alike."""
    by_poster: dict[tuple[str, str | None], list[int]] = {}
    for index in indexes:
        main = groups[index].main
        if company := normal_company(main.company):
            by_poster.setdefault((company, main.country), []).append(index)
    cache: dict[str, set[str]] = {}
    found: dict[int, list[int]] = {}
    for members in by_poster.values():
        for n, a in enumerate(members):
            for b in members[n + 1:]:
                one, other = groups[a].best_description_copy, groups[b].best_description_copy
                if (title_similarity(normal_title(one.title), normal_title(other.title))
                        >= TITLE_MATCH
                        and min(len(_prepared_shingles(one.description or "", cache)),
                                len(_prepared_shingles(other.description or "", cache)))
                        >= SUMMARY_SHINGLES
                        and one.description_is_complete == other.description_is_complete
                        and _text_similarity(one.description, other.description, cache)
                        >= RETITLED_TEXT_MATCH):
                    found.setdefault(a, []).append(b)
                    found.setdefault(b, []).append(a)
    return found


def _town_part(location: str | None, country: str | None) -> str:
    """The town a location starts with, or "" when it names only a country or a region
    ("Deutschland", "Sachsen", "UK"): that can't rule a match out. Most of Adzuna's ads say only
    "Deutschland", and the same job on another site gives its town and full ad (search 8)."""
    first = (location or "").split(",")[0]
    if countries_in(first) and place_list.locate(first, country) is None:
        return ""
    return normal_city(location)


def same_company_spacing(companies: list[str]) -> list[str]:
    """One name for a company written with and without its spaces: FreeHire names some
    employers by their career site's address ("riedelcommunications", "advancedenergy"), which
    the employer's own list writes "Riedel Communications". The spaced name is kept, so a
    division's longer name still begins with it."""
    spaced: dict[str, str] = {}
    for company in companies:
        if company:
            key = company.replace(" ", "")
            if key not in spaced or company.count(" ") > spaced[key].count(" "):
                spaced[key] = company
    return [spaced.get(company.replace(" ", ""), company) if company else company
            for company in companies]


def _same_place(a: FoundJob, b: FoundJob, city_a: str, city_b: str,
                town_a: place_list.Town | None = None,
                town_b: place_list.Town | None = None,
                region_a: place_list.Region | None = None,
                region_b: place_list.Region | None = None) -> bool:
    if a.country and b.country and a.country != b.country:
        return False
    if None not in (a.latitude, a.longitude, b.latitude, b.longitude):
        return _distance_km(a.latitude, a.longitude, b.latitude, b.longitude) <= NEARBY_KM
    # Towns found in the town list compare by where they are: "BB11 3BP" is Burnley, and
    # "Heeley, Sheffield" is Sheffield.
    if town_a is not None and town_b is not None:
        return place_list.distance_km(town_a, town_b) <= NEARBY_KM
    # A borough, county, district or state either contains the other copy's town
    # (for example Farnborough inside Rushmoor District or Hampshire) or rules a match out.
    if town_a is not None and region_b is not None:
        return town_a.lies_in(region_b.code)
    if town_b is not None and region_a is not None:
        return town_b.lies_in(region_a.code)
    # A location like "Germany" or a missing one can't rule a match out.
    return not city_a or not city_b or city_a == city_b or city_a in city_b or city_b in city_a


def _same_ad_listed_apart(a: FoundJob, b: FoundJob,
                          cache: dict[str, set[str]] | None = None) -> bool:
    """One ad for several towns, written one way on one site and another way on another: every
    town ("Dortmund, Essen, ..., Köln") against the first with a count of the others ("Dortmund
    (+ 9 weitere Standorte)"). Each location then reads as another town (Köln, the biggest it
    names, against Dortmund: one ad on two cards in a search of 2026-12-04, scored twice). It is
    one place when a town either lists is near one the other lists and the full texts are
    practically the same."""
    if a.country and b.country and a.country != b.country:
        return False
    listed_a = place_list.towns_named(a.location_text, a.country)
    listed_b = place_list.towns_named(b.location_text, b.country)
    if len(listed_a) < 2 and len(listed_b) < 2 and not (
            place_list.names_more_places(a.location_text)
            or place_list.names_more_places(b.location_text)):
        return False
    return any(place_list.distance_km(one, other) <= NEARBY_KM
               for one in listed_a for other in listed_b) and _both_full_and_similar(
        a, b, TEXT_MATCH, cache)


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _shingles(text: str, size: int = 5) -> set[str]:
    words = fold(text).split()
    return {" ".join(words[i : i + size]) for i in range(max(0, len(words) - size + 1))}


def _prepared_shingles(text: str, cache: dict[str, set[str]] | None) -> set[str]:
    if cache is None:
        return _shingles(text)
    if text not in cache:
        cache[text] = _shingles(text)
    return cache[text]


def _text_similarity(a: str, b: str, cache: dict[str, set[str]] | None = None) -> float:
    sa, sb = _prepared_shingles(a, cache), _prepared_shingles(b, cache)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


def _both_full_and_similar(a: FoundJob, b: FoundJob, threshold: float,
                         cache: dict[str, set[str]] | None = None) -> bool:
    """The texts say it's one job: two full ads alike, or two summaries (Adzuna's first 500
    characters) that are nearly word for word the same. Search 9 showed one recruiter's ad
    twice from two Adzuna summaries."""
    if a.description_is_complete and b.description_is_complete:
        return _text_similarity(a.description, b.description, cache) >= threshold
    if a.description_is_complete or b.description_is_complete:
        return False
    return (min(len(_prepared_shingles(a.description, cache)),
                len(_prepared_shingles(b.description, cache))) >= SUMMARY_SHINGLES
            and _text_similarity(a.description, b.description, cache) >= SUMMARY_TEXT_MATCH)


def _summary_of(a: FoundJob, b: FoundJob, cache: dict[str, set[str]] | None = None) -> bool:
    """One copy is a job site's summary (Adzuna's first 500 characters) of the other's full ad:
    nearly all of it stands word for word in the full text. Search 15 showed one recruiter's
    ad as two cards, scored 88 from the full ad and 75 from the summary; three such pairs had
    0.99-1.0 of the summary in the full ad, the agencies' other ads at most 0.53."""
    if a.description_is_complete == b.description_is_complete:
        return False
    summary, full = (b, a) if a.description_is_complete else (a, b)
    return (len(_prepared_shingles(summary.description, cache)) >= SUMMARY_SHINGLES
            and _text_similarity(summary.description, full.description, cache)
            >= SUMMARY_TEXT_MATCH)


def _same_ad_retitled(a: FoundJob, b: FoundJob, title_a: str, title_b: str,
                      cache: dict[str, set[str]] | None = None) -> bool:
    """One ad under two titles. Level words and reference numbers must still agree, and both
    texts must be long and word for word the same: a short stub proves nothing. Whether a job
    site marked its copy as the whole ad doesn't matter here: one agency's ad came twice from
    one job site, 3,961 characters each and identical, as "Electronics Design Engineer in
    <village>" and "Electrical and Electronics Design Engineer in <town>" (search 25)."""
    for words in (_LEVEL_WORDS, _REFERENCE_NUMBERS):
        if set(words.findall(title_a)) != set(words.findall(title_b)):
            return False
    return (min(len(_prepared_shingles(a.description, cache)),
                len(_prepared_shingles(b.description, cache))) >= RETITLED_SHINGLES
            and _text_similarity(a.description, b.description, cache) >= RETITLED_TEXT_MATCH)


def _same_ad_level_omitted(a: FoundJob, b: FoundJob, title_a: str, title_b: str,
                           cache: dict[str, set[str]] | None = None) -> bool:
    """One ad whose job board dropped a seniority word from the listing title ("Ward Nurse" vs
    "Senior Ward Nurse"): merge only when one title omits level words while the other has them,
    base titles and reference numbers match, the texts match (both full/summaries or a summary
    of the full ad), and the unleveled listing's own ad text states the leveled title verbatim."""
    levels_a, levels_b = set(_LEVEL_WORDS.findall(title_a)), set(_LEVEL_WORDS.findall(title_b))
    if bool(levels_a) == bool(levels_b):
        return False
    if set(_REFERENCE_NUMBERS.findall(title_a)) != set(_REFERENCE_NUMBERS.findall(title_b)):
        return False
    base_a = " ".join(_LEVEL_WORDS.sub(" ", title_a).split())
    base_b = " ".join(_LEVEL_WORDS.sub(" ", title_b).split())
    if not base_a or not base_b or title_similarity(base_a, base_b) < TITLE_MATCH:
        return False
    if not (_both_full_and_similar(a, b, TEXT_MATCH, cache) or _summary_of(a, b, cache)):
        return False
    unleveled, leveled_title = (a, title_b) if not levels_a else (b, title_a)
    return f" {leveled_title} " in f" {fold(unleveled.description)} "


def _same_ad_subtitled(a: FoundJob, b: FoundJob, title_a: str, title_b: str,
                       cache: dict[str, set[str]] | None = None) -> bool:
    """One ad whose listing on another board adds a descriptive subtitle ("Senior Ward Nurse" vs
    "Senior Ward Nurse - Intensive Care / Progression to Lead"): merge only when reference
    numbers match, the shorter title is a word-prefix of the longer one, every extra content
    word of the subtitle appears verbatim in the shorter-titled copy's own ad text, and the
    texts match."""
    if set(_REFERENCE_NUMBERS.findall(title_a)) != set(_REFERENCE_NUMBERS.findall(title_b)):
        return False
    words_a, words_b = title_a.split(), title_b.split()
    if len(words_a) == len(words_b):
        return False
    short_w, long_w, short_job = (
        (words_a, words_b, a) if len(words_a) < len(words_b) else (words_b, words_a, b)
    )
    if len(short_w) < 2 or long_w[:len(short_w)] != short_w:
        return False
    extra = [w for w in long_w[len(short_w):] if len(w) >= 3 and w not in _SUBTITLE_STOPWORDS]
    if not extra:
        return False
    if not (_both_full_and_similar(a, b, TEXT_MATCH, cache) or _summary_of(a, b, cache)):
        return False
    desc = f" {fold(short_job.description)} "
    return all(f" {word} " in desc for word in extra)


def _tag_agency_repeats(groups: list[JobGroup], cache: dict[str, set[str]] | None = None) -> None:
    """Agency ads that closely match an employer's own ad are flagged, not merged."""
    employer_groups = [
        (i, g) for i, g in enumerate(groups) if not is_agency(g.main.company)
    ]
    for group in groups:
        main = group.main
        if not is_agency(main.company):
            continue
        title = normal_title(main.title)
        for i, other in employer_groups:
            candidate = other.main
            if main.country and candidate.country and main.country != candidate.country:
                continue
            if title_similarity(title, normal_title(candidate.title)) < TITLE_MATCH_WITH_TEXT:
                continue
            best = group.best_description_copy
            other_best = other.best_description_copy
            if _text_similarity(best.description, other_best.description, cache) >= (
                    AGENCY_TEXT_MATCH):
                group.possible_duplicate_of = i
                break
