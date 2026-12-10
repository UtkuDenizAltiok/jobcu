"""SAP SuccessFactors career sites (Career Site Builder), through the sitemap each site
publishes for search engines at `/sitemap.xml`. Checked 2026-09-21.

The sitemap comes in two forms:

- **a job feed** (SAP's own site): RSS with every open job's full ad and its place ("Walldorf,
  DE, 69190"), but no posting date;
- **a list of job pages** (Schaeffler, Festo, SICK, KUKA, ZF and most others):
  `/job/{Town}-{Title}-{postcode}/{id}/`, all with the same "last changed" day.

Either way, the posting date is only on the job's own page (`itemprop="datePosted"`), next to
the place, the title and the full ad. So in a search Jobcu first keeps the jobs whose title
matches the search words (and, in a feed, that are in a country searched), and only opens those
pages. A date read in the last three days comes from what Jobcu remembers.

The usual robots.txt closes `/services/` (where SuccessFactors' own RSS search lives) and allows
the job pages and the sitemap; Jobcu checks each company's robots.txt all the same. Big
companies' sitemaps are large (SAP's feed: 16 MB for about 1,000 jobs), so they aren't kept in
memory after reading.
"""

import dataclasses
import hashlib
import html
import itertools
import re
from collections.abc import Iterator
from copy import deepcopy
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from lxml import html as lxml_html
from lxml.etree import ParserError

from jobcu import listmemory
from jobcu import places as place_list
from jobcu.countries import COUNTRIES
from jobcu.freshness import day_at_utc, parse_iso
from jobcu.jobposting import AD_SECTIONS, ad_sections, append_sections, find_job_posting
from jobcu.placenames import OTHER
from jobcu.sources.base import FoundJob, SourceContext, SourceError
from jobcu.sources.budget import BudgetExhausted
from jobcu.sources.careers import CareerSystemSource, Employer
from jobcu.sources.matching import matches_terms
from jobcu.text import html_to_text

G = "{http://base.google.com/ns/1.0}"
SITEMAP = "{http://www.google.com/schemas/sitemap/0.9}"
_DATE_POSTED = re.compile(r"itemprop=[\"']datePosted[\"'][^>]*content=[\"']([^\"']+)[\"']", re.I)
_ZIP = re.compile(r"^[A-Z0-9 -]*\d[A-Z0-9 -]*$")
_JOB_PATH = re.compile(r"/job/([^/]+)/(\d+)/?$")
# Listed pages looked at to tell whether a site's job pages can be read.
READABLE_PAGES = 5


class SuccessFactorsSource(CareerSystemSource):
    id = "successfactors"
    name = "Company career sites (SuccessFactors)"
    system = "successfactors"
    finds_by_title = True  # from the whole list a search reads anyway (find_by_title)
    detail_cache_version = 2  # older readers retained only the first description block
    # Every company has its own address, so a few can be read at once.
    parallel = 4

    def list_jobs(self, employer: Employer, ctx: SourceContext, *, countries=None, start=None,
                  terms=None) -> Iterator[FoundJob]:
        sitemap = f"https://{employer.board}/sitemap.xml"
        if not self.allowed(sitemap, ctx):
            raise SourceError(f"{employer.board} asks automated tools not to read its job list.")
        response = self.get(sitemap, ctx, cache=False)
        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError as exc:
            raise SourceError(f"{self.name} didn't answer with a job list.") from exc
        languages = {"en"}
        for code in countries or ():
            languages.update(COUNTRIES[code].ad_languages)
        if root.tag == "rss":
            titles = []
            for item in root.iterfind("channel/item"):
                job = from_feed(item, employer)
                titles.append(dataclasses.replace(job, description="",
                                                  description_is_complete=False))
                if terms is None:
                    yield job  # the directory check: every job, no pages opened
                elif (not countries or job.country in countries) and matches_terms(
                        terms, languages, job.title, job.description):
                    yield self._dated(job, ctx)
            self._lists[employer.board] = titles
            return
        listed = [job for loc in root.iterfind(f"{SITEMAP}url/{SITEMAP}loc")
                  if (job := from_page_address((loc.text or "").strip(), employer)) is not None]
        self._lists[employer.board] = listed
        if terms is None:
            yield from listed
            return
        # The whole list, matching or not: a job's first sight dates it where its page
        # gives no date (listmemory).
        sights = listmemory.note(self.id, employer.board, [job.source_job_id for job in listed],
                                 now=ctx.started_at)
        read, unread = [], []
        for job in listed:
            if matches_terms(terms, languages, job.title):
                full = self._from_page(job, ctx)
                if full is not None and full.posted_at is None:
                    posted, precision = listmemory.posted(sights.get(job.source_job_id), start)
                    full = dataclasses.replace(full, posted_at=posted, date_precision=precision)
                if full is not None:
                    read.append(full)
            elif new := _new_in_searched_country(job, sights, countries, start):
                unread.append(new)
        yield from same_ad_twice(read)
        # Titles the search words miss go to the person's AI like other career sites' (their
        # titles it keeps are opened later, `load_details`). Only jobs new on the list since its
        # last reading: every open job's title each search would be thousands, nearly all old.
        # Such titles gave four of one search's cards at 70 or more on other career sites, the
        # best match of the list among them, while this site's were never looked at.
        yield from unread

    @property
    def _lists(self) -> dict[str, list[FoundJob]]:
        """Each site's whole list as this search read it: titles and addresses, no ads."""
        if not hasattr(self, "_read_lists"):
            self._read_lists = {}
        return self._read_lists

    def find_by_title(self, employer: Employer, title: str, ctx: SourceContext) -> list[FoundJob]:
        """The site's listed jobs, for the employer's own posting of a job only job sites had
        (employerpostings.py picks the closest titles and opens only their pages). Every job's
        title is in its address or the feed, and the search has already read the whole list,
        so this costs no request; a list the search didn't read is read once."""
        if employer.board not in self._lists:
            for _ in self.list_jobs(employer, ctx):
                pass
        return [dataclasses.replace(job, title=_title_after_town(job.title))
                for job in self._lists.get(employer.board, ())]

    def load_details(self, job: FoundJob, ctx: SourceContext) -> FoundJob:
        """A job listed only by its address (a title the search words missed): its page's
        title, place, ad and date. Where the page gives no date, its first sight stands."""
        full = self._from_page(job, ctx)
        if full is None:
            return job
        if full.posted_at is None:
            full = dataclasses.replace(full, posted_at=job.posted_at,
                                       date_precision=job.date_precision)
        return full

    def readable(self, employer: Employer, ctx: SourceContext) -> bool:
        """Some sites' job pages show only the title and need scripts for the rest: one page
        must carry its ad or its posting date. The first pages listed can be closed jobs'
        notices, so a few are looked at."""
        for job in itertools.islice(self.list_jobs(employer, ctx), READABLE_PAGES):
            page = self._page(job, ctx) or ""
            found = read_page(page)
            if not found.get("gone"):
                return date_posted(page) is not None or bool(found.get("has_description"))
        return False

    def _page(self, job: FoundJob, ctx: SourceContext) -> str | None:
        opened = self._open(job, ctx)
        return opened[0] if opened else None

    def _open(self, job: FoundJob, ctx: SourceContext) -> tuple[str, str] | None:
        """The job's page and the address it ended at."""
        if not self.allowed(job.url, ctx):
            return None
        try:
            response = self.get(job.url, ctx, cache=False)
        except (SourceError, BudgetExhausted):
            return None
        return response.text, str(response.url)

    def _dated(self, job: FoundJob, ctx: SourceContext) -> FoundJob:
        """A feed job with its posting day, from memory or from its page."""
        # Imported here: the job memory itself imports the sources (through dedupe).
        from jobcu import jobstore

        known = jobstore.remembered_ad(job, reader_version=self.detail_cache_version)
        if known is not None and known.posted_at:
            return dataclasses.replace(known, date_precision="day")
        page = self._page(job, ctx) or ""
        found = read_page(page)
        posted = date_posted(page)
        description = append_sections(
            job.description, [("Original ad", [found.get("description", "")])])
        dated = dataclasses.replace(
            job, posted_at=day_at_utc(posted.date()) if posted else job.posted_at,
            date_precision="day" if posted else job.date_precision, description=description,
            description_is_complete=(bool(job.description.strip()) and job.description_is_complete)
            or bool(found.get("has_description")))
        jobstore.remember_ad(dated, reader_version=self.detail_cache_version)
        return dated

    def _from_page(self, job: FoundJob, ctx: SourceContext) -> FoundJob | None:
        """Everything about a listed job from its own page, or None if it can't be read."""
        opened = self._open(job, ctx)
        if opened is None:
            return None
        page, address = opened
        found = read_page(page)
        if found.get("gone"):
            return None
        location, code = place(_main_place(found, job.location_text))
        posted = date_posted(page)
        return dataclasses.replace(
            job,
            source_context=version_of(address, page, employer_board(job)),
            title=found.get("title") or _title_after_town(job.title),
            company=found.get("company") or job.company,
            location_text=location or job.location_text,
            country=code or job.country,
            posted_at=day_at_utc(posted.date()) if posted else None,
            date_precision="day" if posted else "unknown",
            description=found.get("description") or "",
            description_is_complete=bool(found.get("has_description")),
        )


def _main_place(found: dict[str, str], address_town: str | None) -> str:
    """The page's place for the job. A job posted for several towns lists each, in no set
    order: one Nordex job listed "Sarriguren, ES", "Rostock, DE" and "Hamburg, DE", and the
    first was taken, so the job was in Spain on one reading (outside the countries searched)
    and in Rostock on another, never matching the Hamburg copy job sites had. The site's own
    address for the job names its main town ("/job/Hamburg-Power-Electronics-Engineer-...")."""
    listed = [line for line in (found.get("places") or "").split("\n") if line]
    town = (address_town or "").casefold()
    if town and len(listed) > 1:
        for candidate in listed:
            name, _ = place(candidate)
            if name and name.split(",")[0].strip().casefold() == town:
                return candidate
    return found.get("place") or ""


# A job page's address on sites that number their vacancies: ".../job/Town-Title/3387-de_DE/".
_VACANCY_ADDRESS = re.compile(r"/(\d+)-([a-z]{2})_[A-Z]{2}/?$")
_PAGE_LANGUAGE = re.compile(r"<html\b[^>]*\blang\s*=\s*[\"']([A-Za-z]{2})\b")


def employer_board(job: FoundJob) -> str:
    return job.source_job_id.rsplit("/", 1)[0]


def version_of(address: str, page: str, board: str) -> dict[str, str]:
    """What a job page says about being one language version of a vacancy.

    These sites list every vacancy once per language, under different numbers (440 pairs
    among one site's 919 listed pages, November 2026), and each became its own card: the same
    job twice, 12 points apart where only one version was in a language the person spoke.
    Sites that number their vacancies send both pages to an address with that number and the
    language ("/3387-de_DE/", "/3387-en_US/"): the site's own word that they are one vacancy
    (`requisition`). The page's language tells the versions apart."""
    context = {}
    vacancy = _VACANCY_ADDRESS.search(urlsplit(address).path)
    if vacancy:
        context["requisition"] = f"{board}/vacancy-{vacancy.group(1)}"
    language = vacancy.group(2) if vacancy else None
    if language is None and (tagged := _PAGE_LANGUAGE.search(page or "")):
        language = tagged.group(1).lower()
    if language:
        context["language"] = language
    return context


# How much of two pages' lines must be the same for two language listings to be one ad whose
# text wasn't translated (only the page around it is in each language).
SAME_LINES = 0.5


def same_ad_twice(jobs: list[FoundJob]) -> list[FoundJob]:
    """Marks one employer's jobs that are one ad under two listings as one vacancy, on sites
    that don't number their vacancies. Two listings with the same title, place and posting day
    are one when their pages carry the very same text, or are in different languages with
    mostly the same lines: such sites show the untranslated ad under each language's listing
    (10 of 10 pairs on one site, half to three quarters of their lines alike). Listings with
    other titles, places, days or texts stay different vacancies."""
    buckets: dict[tuple, list[int]] = {}
    for index, job in enumerate(jobs):
        if (job.description.strip() and job.description_is_complete
                and "requisition" not in job.source_context):
            day = job.posted_at.date() if job.posted_at else None
            buckets.setdefault((" ".join(job.title.split()).casefold(), job.location_text or "",
                                day), []).append(index)
    marked = list(jobs)
    for indexes in buckets.values():
        first = indexes[0]
        lines = _lines(jobs[first])
        same = [first, *(i for i in indexes[1:] if _one_ad(jobs[first], lines, jobs[i]))]
        if len(same) > 1:
            mark = hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()[:16]
            for index in same:
                job = marked[index]
                marked[index] = dataclasses.replace(job, source_context={
                    **job.source_context, "requisition": f"{employer_board(job)}/ad-{mark}"})
    return marked


def _lines(job: FoundJob) -> set[str]:
    return {" ".join(line.split()) for line in job.description.splitlines() if line.strip()}


def _one_ad(job: FoundJob, lines: set[str], other: FoundJob) -> bool:
    theirs = _lines(other)
    if lines == theirs:
        return True
    languages = {job.source_context.get("language"), other.source_context.get("language")}
    return (None not in languages and len(languages) == 2
            and len(lines & theirs) >= SAME_LINES * max(len(lines), len(theirs)))


def date_posted(page: str) -> datetime | None:
    """The posting day a job page gives search engines, in either of the usual forms."""
    match = _DATE_POSTED.search(page or "")
    if match:
        text = match.group(1).strip()
        try:  # "Wed Sep 09 02:00:00 UTC 2026"
            return datetime.strptime(text, "%a %b %d %H:%M:%S %Z %Y").replace(tzinfo=UTC)
        except ValueError:
            parsed = parse_iso(text)
            if parsed:
                return parsed
    posting = find_job_posting(page)
    return posting.date_posted if posting else None


def _untyped_job_block(doc):
    """The block that holds the ad on a page whose job layout names no type.

    Sites with their own job layout mark the title and the ad inside a block that says only
    that it is an item (`<div class="jobDisplayShell" itemscope>`), not that it is a job
    posting. Read as "some other item", it hid the whole ad: the jobs of five of the 49
    employers read in November 2026 (large engineering employers) came in with their page
    address for a title and no text, and were scored from that alone. A block of another
    named type (an organisation, a related item) is still not the job."""
    for node in doc.iter():
        if not {'title', 'description'} & set((node.get('itemprop') or '').split()):
            continue
        block = next((a for a in node.iterancestors() if 'itemscope' in a.attrib), None)
        return block if block is not None and not (block.get('itemtype') or '').strip() else None
    return None


# The longest notice a job page shows instead of a job that is gone.
_NOTICE_CHARS = 200
_JOB_BLOCK = '//*[contains(concat(" ", normalize-space(@class), " "), " jobDisplayShell ")]'


def _job_is_gone(doc) -> bool:
    """True when the page's job block holds a short notice and nothing of a job.

    Sitemaps keep listing jobs after they close; their pages then answer normally and say
    "Sorry, this position has been filled" where the ad was (three of the 49 employers' first
    listed pages, November 2026). Such a page became a job with its address for a title, no
    text and no date. A block with a title, a layout, a part the site fills in later or a link
    to apply is a job, however little of it can be read."""
    blocks = doc.xpath(_JOB_BLOCK)
    if len(blocks) != 1:
        return False
    for node in blocks[0].iter():
        if not isinstance(node.tag, str):
            continue
        classes = node.get('class') or ''
        if (node.get('itemprop') or node.tag == 'a' or '-' in node.tag
                or 'joblayouttoken' in classes or 'customPlugin' in classes):
            return False
    return len(" ".join(blocks[0].text_content().split())) <= _NOTICE_CHARS


def read_page(page: str) -> dict[str, str]:
    """Title, place, company and ad text from the data a job page marks for search engines;
    `gone` when the page shows a notice in place of the job."""
    try:
        doc = lxml_html.document_fromstring(page or "<html></html>")
    except (ParserError, ValueError):
        return {}
    if _job_is_gone(doc):
        return {"gone": "yes"}

    def is_job_scope(node) -> bool:
        return any(kind.rstrip('/').rsplit('/', 1)[-1] == 'JobPosting'
                   for kind in (node.get('itemtype') or '').split())

    scopes = [node for node in doc.iter() if is_job_scope(node)]
    scope = scopes[0] if scopes else _untyped_job_block(doc)
    if scope is None:
        scope = doc

    def belongs(node) -> bool:
        # A nested organization/related vacancy is not part of this job's ad text.
        for ancestor in node.iterancestors():
            if ancestor is scope:
                return True
            if 'itemscope' in ancestor.attrib:
                return False
        return node is scope

    fields: dict[str, list[str]] = {}
    wanted = {"description", "title", *(key for key, _ in AD_SECTIONS)}
    for node in scope.iter():
        # lxml comment nodes ignore the get() default and return None.
        props = set((node.get('itemprop') or '').split()) & wanted
        if not props or not belongs(node):
            continue
        for prop in props:
            if prop == "description" and 'itemscope' in node.attrib and node is not scope:
                continue
            if prop == "description" and any(
                    prop in (a.get('itemprop') or '').split() for a in node.iterancestors()):
                continue  # its outer description already includes this text
            clean = deepcopy(node)
            for nested in clean.xpath('.//*[@itemscope]'):
                if (nested.getparent() is not None and (is_job_scope(nested)
                        or 'hiringOrganization' in (nested.get('itemprop') or '').split())):
                    nested.drop_tree()
            text = html_to_text(
                node.get('content') or lxml_html.tostring(clean, encoding='unicode'))
            if text:
                fields.setdefault(prop, []).append(text)

    def every(prop: str) -> list[str]:
        found = []
        for node in scope.iter():
            if prop not in (node.get('itemprop') or '').split():
                continue
            if any(is_job_scope(a) and a is not scope for a in node.iterancestors()):
                continue
            if content := (node.get('content') or '').strip():
                found.append(content)
        return list(dict.fromkeys(found))

    def first(prop: str) -> str:
        return next(iter(every(prop)), "")

    posting = find_job_posting(page)
    description = "\n\n".join(dict.fromkeys(fields.get('description', [])))
    has_description = bool(description) or bool(posting and posting.description_is_complete)
    if posting and posting.original_description:
        structured = posting.original_description
        plain, other = " ".join(description.split()), " ".join(structured.split())
        if not plain:
            description = structured
        elif other != plain:
            description = append_sections(description, [("Original structured ad", [structured])])
    description = append_sections(description, ad_sections(fields))
    if posting:
        description = posting.with_sections(description) if description else posting.description
    fallback_place = ", ".join(p for p in (posting.location_text, posting.country) if p) \
        if posting else ""
    return {
        # A page that marks its title twice (a heading and a layout part) names one title:
        # joined, "Hardware Engineer Hardware Engineer" matched no other copy of the job.
        "title": " ".join(dict.fromkeys(fields.get('title', [])))
                 or (posting.title if posting else ""),
        "place": first('streetAddress') or first('addressLocality') or fallback_place,
        # A job posted for several towns lists each, in no set order (one line each).
        "places": "\n".join(every('streetAddress') or every('addressLocality')),
        "company": first('hiringOrganization')
                   or (posting.company if posting else ""),
        "description": description,
        "has_description": "yes" if has_description else "",
    }


def place(text: str) -> tuple[str | None, str | None]:
    """("Walldorf, Germany", "DE") from "Walldorf, DE, 69190"; the country is the last
    two-letter code ("Burlington, MA, US, 01803" is in the US)."""
    parts = [part.strip() for part in (text or "").split(",") if part.strip()]
    written = next((part for part in reversed(parts) if re.fullmatch(r"[A-Z]{2}", part)), None)
    code = "GB" if written == "UK" else written
    town = [part for part in parts if part != written and not _ZIP.match(part)]
    if code in COUNTRIES:
        town.append(COUNTRIES[code].name)
    return (", ".join(town) or None), code


def from_feed(item, employer: Employer) -> FoundJob:
    raw_place = item.findtext(f"{G}location") or ""
    location, code = place(raw_place)
    title = (item.findtext("title") or "").strip()
    # Titles end with the place in brackets: "Hardware Engineer (Walldorf, DE, 69190)".
    if raw_place and title.endswith(f"({raw_place})"):
        title = title[: -len(raw_place) - 2].strip()
    job_id = (item.findtext("guid") or item.findtext(f"{G}id") or "").strip()
    return FoundJob(
        source="successfactors",
        source_job_id=f"{employer.board}/{job_id}",
        url=(item.findtext("link") or "").strip(),
        title=title,
        company=(item.findtext(f"{G}employer") or "").strip() or employer.name,
        location_text=location,
        country=code,
        description=html_to_text(html.unescape(item.findtext("description") or "")),
        description_is_complete=True,
    )


_DE_ZIP = re.compile(r"^\d{5}$")
_DE_STATE_CODES = frozenset({
    "BW", "BY", "BE", "BB", "HB", "HH", "HE", "MV", "NI", "NW", "NRW", "RP", "SL", "SN", "ST",
    "SH", "TH",
})


def from_page_address(url: str, employer: Employer) -> FoundJob | None:
    """What a job page's address tells: "/job/Bühl-Praktikum-HR-(dmw)-77815/1108248501/".

    The words are the town and the title, which is enough to match the search words. The town
    is looked up in the supported countries only to learn where a company hires (the directory
    check); in a search the page itself says where the job is.
    """
    match = _JOB_PATH.search(urlsplit(url).path)
    if not match:
        return None
    words = [word for word in unquote(match.group(1)).split("-") if word]
    had_de_zip = bool(words and _DE_ZIP.match(words[-1]))
    if words and _ZIP.match(words[-1]):
        words = words[:-1]
    town = _leading_town(words)
    if had_de_zip and town and town.country == "DE" and len(words) > 2 and (
            words[-1] in _DE_STATE_CODES):
        words = words[:-1]
    return FoundJob(
        source="successfactors",
        source_job_id=f"{employer.board}/{match.group(2)}",
        url=url,
        title=" ".join(words),
        company=employer.name,
        location_text=town.name if town else None,
        country=town.country if town else OTHER,
    )


def _leading_town(words: list[str]):
    """The town the address starts with ("Frankfurt-am-Main-…"), in a supported country."""
    found = _town_and_length(words)
    return found[0] if found else None


def _town_and_length(words: list[str]):
    for length in (3, 2, 1):
        name = " ".join(words[:length])
        towns = [town for code in COUNTRIES if (town := place_list.find(name, code))]
        if towns:
            return max(towns, key=lambda town: town.people), length
    # An address drops the mark between the halves of a double name: Seagate's
    # "/job/DerryLondonderry-…" for Derry~Londonderry, whose 11 jobs counted as nowhere.
    halves = _JOINED_NAME.findall(words[0]) if words else []
    if len(halves) > 1 and "".join(halves) == words[0]:
        for half in halves:
            towns = [town for code in COUNTRIES if (town := place_list.find(half, code))]
            if towns:
                return max(towns, key=lambda town: town.people), 1
    return None


_JOINED_NAME = re.compile(r"[A-ZÄÖÜ][a-zäöüß]+")


def _new_in_searched_country(job: FoundJob, sights: dict, countries, start) -> FoundJob | None:
    """A listed job whose address names a town in a country searched and that is new on the
    list since its last reading (dated to its first sight, `listmemory`), with the title its
    address spells after the town; None for any other."""
    if not countries or job.country not in countries:
        return None
    sight = sights.get(job.source_job_id)
    if not listmemory.is_new(sight, start):
        return None
    posted, precision = listmemory.posted(sight, start)
    return dataclasses.replace(job, title=_title_after_town(job.title), posted_at=posted,
                               date_precision=precision)


# Addresses drop the slashes of "(m/w/d)", which the duplicate rules then took for a word of
# the title. Require m + (w or f) + (d or x) so technical acronyms like (WiFi) or (FW) stay.
_ADDRESS_GENDER = re.compile(r"\s*\(([mwdfxi]{3,4})\)(?=\s|$)", re.IGNORECASE)


def _strip_address_gender(title: str) -> str:
    def drop(match: re.Match) -> str:
        letters = set(match.group(1).lower())
        if "m" in letters and ({"w", "f"} & letters) and ({"d", "x"} & letters):
            return ""
        return match.group(0)

    return " ".join(_ADDRESS_GENDER.sub(drop, title).split())


def _title_after_town(title: str) -> str:
    """The title an address spells after its town ("München Hardware Engineer" from
    "/job/München-Hardware-Engineer-%28mwd%29-80331/1/"); the whole words where no town leads."""
    words = title.split()
    found = _town_and_length(words)
    title = " ".join(words[found[1]:]) if found and words[found[1]:] else title
    return _strip_address_gender(title) or title
