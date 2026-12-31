"""Turning job ad HTML into clean plain text."""

import html
import re
import unicodedata

from lxml import html as lxml_html
from lxml.etree import ParserError

_BLOCK_TAGS = ("p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr",
               "section", "article", "header", "footer", "table")


# A tag left in the text after converting: the site sent its HTML escaped ("&lt;p&gt;").
_LEFTOVER_TAG = re.compile(
    r"</?(?:p|div|br|li|ul|ol|h[1-6]|strong|b|em|i|u|span|a|table|tr|td|section)\b[^<>]*>",
    re.IGNORECASE,
)

# Characters no text needs and lxml refuses to hold (control characters other than tab and line
# breaks, unpaired surrogates, non-characters): one in a single Arbeitnow ad (2026-11-27)
# stopped the reading of that whole source for the search.
_UNUSABLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff￾￿]")


# Invisible formatting marks (soft hyphens, zero-width spaces/joiners, BOM) that job feeds
# embed inside words ("Teil\xadkonzernen", "Team\u200b (m/f/d)"), breaking search-word
# matching, duplicate comparison, and clean display.
_INVISIBLE = re.compile(r"[\u00ad\u200b-\u200d\ufeff]")


def job_notes(text: str, job_id: str, jobs: int) -> str:
    """Quotes from another job in a research batch cannot support this job's evidence."""
    headings = list(re.finditer(
        r"(?im)^\s*(?:#{1,6}\s*)?(?:\*{1,2}|_{1,2})?(?:JOB\s+)?(J\d+)\b"
        r"(?:\*{1,2}|_{1,2})?", text))
    if not headings:
        return text if jobs == 1 else ""
    matches = [i for i, heading in enumerate(headings)
               if heading[1].casefold() == job_id.casefold()]
    if len(matches) != 1:
        return ""  # missing/duplicate IDs do not establish a unique evidence paragraph
    index = matches[0]
    end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
    return text[headings[index].end():end]


def strip_invisible(text: str) -> str:
    """Remove invisible formatting characters without altering visible text or spaces."""
    return _INVISIBLE.sub("", text)


# A character reference: "&amp;", "&#038;", "&#x2013;". Only whole ones, with their ";": in
# plain text "R&D" or "AT&T" is written as it is meant.
_REFERENCE = re.compile(r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")


def decode_references(text: str) -> str:
    """Plain text with its character references decoded, also when a site escaped it twice
    ("&amp;amp;" → "&"). An unknown name ("&foo;") stays as it is."""
    for _ in range(3):
        if "&" not in text:
            break
        decoded = _REFERENCE.sub(lambda reference: html.unescape(reference.group(0)), text)
        if decoded == text:
            break
        text = decoded
    return text


def html_to_text(markup: str | None) -> str:
    if not markup:
        return ""
    if "<" not in markup:
        # Text without tags can still be escaped: HTML sent as "&lt;p&gt;", or plain text with
        # "&amp;" in it (Reed's and JSearch's ads, Daimler Truck's titles).
        markup = decode_references(markup)
    text = _to_text(markup)
    if "&" in text:
        # A site that escapes its text twice leaves "&amp;" or "&#8211;" (BAE Systems' titles)
        # after the HTML is read: shown as such, and a different title to match copies by.
        text = tidy(decode_references(text))
    # HTML escaped inside HTML (Arbeitnow sometimes): the first pass leaves the inner tags.
    return _to_text(text) if _LEFTOVER_TAG.search(text) else text


def _to_text(markup: str) -> str:
    markup = _UNUSABLE.sub(" ", markup)
    if "<" not in markup:
        return tidy(markup)
    try:
        root = lxml_html.fragment_fromstring(markup, create_parent="div")
    except (ParserError, ValueError):
        return tidy(re.sub(r"<[^>]+>", " ", markup))
    for bad in root.xpath("//script|//style|//noscript"):
        bad.drop_tree()
    for element in root.iter(*_BLOCK_TAGS):
        element.tail = "\n" + (element.tail or "")
        if element.tag == "li":
            element.text = "• " + (element.text or "")
    return tidy(root.text_content())


def tidy(text: str) -> str:
    text = _INVISIBLE.sub("", text)
    text = _UNUSABLE.sub(" ", text).replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalise(text: str | None) -> str:
    """For comparing words: lower case, accents removed ("München" → "munchen"), punctuation as
    spaces."""
    text = _INVISIBLE.sub("", text or "")
    text = unicodedata.normalize("NFKD", text.replace("ß", "ss"))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


# Any line containing a job requirement, language, work-right, clearance, compensation, workplace
# or role-task word is NEVER trimmed by `trim_ad_boilerplate`.
_PROTECT_AD_FACT = re.compile(
    r"\b(?:"
    r"require\w*|must\b|mandatory|essential|qualif\w*|degree|bachelor|master|phd|doctorate|"
    r"diploma|years?\b|experience|erfahrung|studium|abschluss|kenntniss\w*|voraussetzung\w*|"
    r"licen[cs]e\w*|registration|certif\w*|approbation|"
    r"language\w*|english|german|deutsch|french|fran[cç]ais|dutch|nederlands|spanish|italian|"
    r"fluent|native|bilingual|cefr|[abc][12]\b|sprach\w*|"
    r"citizen\w*|nationalit\w*|staatsangeh\w*|clearance|vetting|sicherheits[uü]berpr\w*|"
    r"itar|export control|visa|sponsor\w*|right to work|work permit|arbeitserlaubnis|"
    r"aufenthaltstitel|nato|defen[cs]e|military|security\b|"
    r"salary|gehalt|compensation|remote|hybrid|on-?site|home ?office|relocat\w*|"
    r"full-?time|part-?time|vollzeit|teilzeit|intern\w*|praktik\w*|werkstudent\w*|student\w*|"
    r"responsibilit\w*|aufgaben|duties|deliverable\w*|standort\w*|location\w*"
    r")",
    re.IGNORECASE,
)

# Standalone legal footers (EEO, GDPR/privacy notices, cookie banners, no-agency disclaimers,
# TTY/E-Verify notices) that add tokens to scoring without carrying any job-fit fact.
_AD_BOILERPLATE = re.compile(
    r"(?:"
    r"equal (?:employment )?opportunity(?: employer)?|"
    r"without regard to (?:race|color|colour|religion|sex|gender|age|sexual orientation)|"
    r"all qualified applicants will receive consideration|"
    r"protected veteran|affirmative action|"
    r"reasonable accommodation\w*.*disabilit|applicants with disabilit|"
    r"chancengleichheit|schwerbehinderte|allgemeine[ns]? gleichbehandlungsgesetz|"
    r"unabh[aä]ngig von geschlecht|gleichbehandlung|"
    r"unsolicited (?:resumes|cvs|applications)|"
    r"we do not accept unsolicited|no (?:recruitment )?agencies(?: please)?|"
    r"(?:recruitment|staffing) agenc(?:y|ies).*?(?:fee|agreement|unsolicited)|"
    r"personaldienstleister|personalvermittl\w*|"
    r"privacy (?:policy|notice)|datenschutzerkl[aä]rung|datenschutzhinweis|"
    r"\b(?:gdpr|dsgvo)\b|data controller|verantwortliche stelle|"
    r"personal data (?:will be|is) processed|personenbezogene daten|"
    r"cookie (?:policy|notice)|cookies on this (?:site|website)|"
    r"right to withdraw (?:your )?consent|"
    r"e-verify|tty/?tdd|pay transparency nondiscrimination|know your rights"
    r")",
    re.IGNORECASE,
)
_BOILERPLATE_MIN_CHARS = 60


def trim_ad_boilerplate(text: str) -> str:
    """Drop standalone legal/EEO/GDPR/no-agency boilerplate lines before scoring while keeping
    every remaining line verbatim (and never removing any line that mentions requirements,
    languages, citizenship, clearance, visas, duties, salary, contract type, or location)."""
    if not text:
        return text
    kept = []
    for line in text.split("\n"):
        stripped = line.strip()
        if (len(stripped) >= _BOILERPLATE_MIN_CHARS
                and _AD_BOILERPLATE.search(stripped)
                and not _PROTECT_AD_FACT.search(stripped)):
            continue
        kept.append(line)
    trimmed = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return trimmed or text
