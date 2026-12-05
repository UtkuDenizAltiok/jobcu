"""Which search words brought which jobs, and how good those jobs were.

Job sites match words literally, so the words a reading of the person's documents writes decide
what a search can find: on the same day and the same sites, two AI setups' words found different
good jobs (twin searches, December 2026), and nothing showed which words did the finding. Each
ad now carries the words that brought it (`FoundJob.found_by`): those of the requests a site
answered with it (sources record them as they read, `SourceContext.found`), or, for a list read
whole, the words that match its title or, for field words, its text. A request that asks for
any of several words credits those that match the ad, or all of them when none visibly does
(the site's own matching found it).

After each search, every search word gets a row (table `search_word_yield`): the jobs it
brought, those no other word brought, how many were scored and shown, the good ones and the
best score. Words that bring good jobs can then be kept and words that bring none replaced,
for any person, language and provider; a word with no row in a search wasn't one of its words.
"""

from collections import defaultdict
from collections.abc import Iterable

from jobcu import db
from jobcu.keywords import SearchTerm, country_key
from jobcu.sources.matching import prepared, prepared_term_matches
from jobcu.text import normalise

# A shown job scored this high is one the person reads (they rarely look below it).
GOOD_SCORE = 70
# The row of jobs no search word brought: career-site titles the title check let in.
NO_WORD = ""


def attach(jobs: Iterable, words_found: dict[str, list[list[str]]],
           terms: list[SearchTerm]) -> None:
    """Gives each ad the search words that brought it, as the search wrote them."""
    spelled: dict[str, str] = {}
    # Each word's normalised parts once, and each ad's text once, however many words there are.
    words: dict[str, tuple[str, list[str]]] = {}
    for term in terms:
        spelled.setdefault(normalise(term.text), term.text)
        words.setdefault(term.text, (term.kind, normalise(term.text).split()))
    for job in jobs:
        ad = _Ad(job)
        found: list[str] = []
        asked = words_found.get(str(job.source_job_id)) or []
        for request in asked:
            named = [spelled.get(normalise(word), word) for word in request]
            if len(named) > 1:
                # Any of several words: those the ad visibly matches, else all (the site's own
                # matching found it).
                named = [word for word in named if ad.matches(
                    *words.get(word, ("job_title", normalise(word).split())))] or named
            found += [word for word in named if word not in found]
        if not asked:
            found = [text for text, (kind, parts) in words.items() if ad.matches(kind, parts)]
        job.found_by = found


class _Ad:
    """An ad's title and text, made ready once for many words."""

    def __init__(self, job) -> None:
        self.title = prepared(job.title or "")
        self.description = job.description or ""
        self._text: tuple[str, str] | None = None

    def matches(self, kind: str, parts: list[str]) -> bool:
        """As a source reading a whole list matches: job titles against the title, field words
        also against the ad's text."""
        if prepared_term_matches(parts, self.title):
            return True
        if kind != "field_or_skill" or not self.description:
            return False
        if self._text is None:
            self._text = prepared(self.description)
        return prepared_term_matches(parts, self._text)


def summarise(groups: list, scores: dict[int, int | None], shown: Iterable[int],
              terms: list[SearchTerm]) -> list[dict]:
    """Per search word (and one row for jobs no word brought): the jobs it brought, those no
    other word brought, how many were scored and shown, the good ones (shown, GOOD_SCORE or
    more) and the best score. `scores` has a score (or None) for each job scored."""
    shown = set(shown)
    kinds: dict[str, tuple[str, str]] = {}
    for term in terms:
        kinds.setdefault(term.text, (term.language, term.kind))
    brought: dict[str, set[int]] = defaultdict(set)
    words_of: dict[int, set[str]] = {}
    for index, group in enumerate(groups):
        copies = [copy for copy in group.copies if not copy.older_copy]
        if not copies:
            continue
        words = {word for copy in copies for word in copy.found_by}
        words_of[index] = words
        for word in words or {NO_WORD}:
            brought[word].add(index)
    rows = []
    for word in [*kinds, *sorted(set(brought) - set(kinds))]:
        indexes = brought.get(word, set())
        scored = [scores[i] for i in indexes if scores.get(i) is not None]
        good = [i for i in indexes if i in shown and (scores.get(i) or 0) >= GOOD_SCORE]
        language, kind = kinds.get(word, ("", "none" if word == NO_WORD else "other"))
        rows.append({
            "word": word, "language": language, "kind": kind, "jobs": len(indexes),
            "only_this": sum(1 for i in indexes if words_of.get(i, set()) <= {word}),
            "scored": len(scored), "shown": sum(1 for i in indexes if i in shown),
            "good": len(good), "good_only_this": sum(
                1 for i in good if words_of.get(i, set()) <= {word}),
            "best": max(scored) if scored else None,
        })
    return rows


def save(search_id: int, rows: list[dict], *, identity: str | None = None,
         countries: list[str] | None = None) -> None:
    """Keeps a search's rows, replacing any it had (a re-decided search counts again), with the
    documents (`identity`) and countries its words were for."""
    with db.connect() as conn:
        conn.execute("DELETE FROM search_word_yield WHERE search_id = ?", (search_id,))
        conn.executemany(
            "INSERT OR REPLACE INTO search_word_yield (search_id, word, language, kind, jobs, "
            "only_this, scored, shown, good, good_only_this, best, identity, countries) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(search_id, row["word"], row["language"], row["kind"], row["jobs"],
              row["only_this"], row["scored"], row["shown"], row["good"],
              row["good_only_this"], row["best"], identity, country_key(countries))
             for row in rows])


def of_search(search_id: int) -> list[dict]:
    """A search's rows, the words that brought most good jobs first."""
    with db.connect() as conn:
        found = conn.execute(
            "SELECT word, language, kind, jobs, only_this, scored, shown, good, good_only_this, "
            "best FROM search_word_yield WHERE search_id = ? "
            "ORDER BY good DESC, jobs DESC, word", (search_id,)).fetchall()
    names = ("word", "language", "kind", "jobs", "only_this", "scored", "shown", "good",
             "good_only_this", "best")
    return [dict(zip(names, row, strict=True)) for row in found]
