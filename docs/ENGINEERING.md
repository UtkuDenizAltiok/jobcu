# Jobcu architecture

Current implementation reference. Source permissions and dated protocol evidence are in
[SOURCES](SOURCES.md); setup and checks are in [CONTRIBUTING](../CONTRIBUTING.md).
Code and tests define behavior. Historical discussions and completed changes remain in Git.

## Runtime and persistence

`launcher.py` runs a FastAPI server on 127.0.0.1 and opens the plain HTML/CSS/JavaScript UI.
`build.py` binds the loaded build fingerprint at import, so an old process cannot identify
itself as a newly edited checkout. State-changing routes require `X-Jobcu: 1`; CSP and local
binding constrain browser access.

`paths.py` locates private data outside every checkout. SQLite migrations are additive and
numbered; `db.py` currently includes migration 35. The database runs in WAL mode, so the
many parts of a search that write at once (every source counts its requests) never wait for a
reader, and a commit doesn't wait for the disk. Keys, settings, uploaded documents, logs,
reviews and capture files stay private. Reset actions are explicit, scoped and protect usage
counters, settings and keys. Secure deletion/compaction is app-file behavior, not a promise
about SSD snapshots or external backups.

## Search pipeline

Every search's result list is kept (`jobstore.KEPT_SEARCH_LISTS`, 90): `GET /api/searches` lists
them by start and window, and `GET /api/search/{id}` shows one as it finished, through the same
view as the current search (`search_api._view`) with today's marks; corrections and recovery stay
with the latest search, whose job pool Jobcu keeps. The page's "Results from" list picks one.

`search.py` coordinates background work; the UI polls progress. Budget/capture admission
happens before a new search is created or source collection begins, including with cached setup.

1. Parse documents into a profile, interpret geography/conditions, generate multilingual
   search words, and refresh discovered employers when due. These readings are made once per
   profile with the careful model and effort (`reasoning_effort`); the many small steps (title
   check, scoring, structuring look-ups) use the everyday setting (`scoring_effort`; the person
   chooses both in Settings, "How much the AI thinks"), so a cheaper everyday setting never
   changes which ads a search finds. Job sites match words
   literally and each reading words its list a little differently, so a profile's first writing
   also asks once for the spellings, compound forms and word orders its list lacks (up to 8 titles
   and 5 field words per language after the list's own; `keywords.VARIANTS_PROMPT`), and words
   earlier readings of
   the same documents and note wrote, and the newest lacks, follow its own for 60 days (up to 8
   titles and 5 field words per language; `keywords.with_earlier_words`, table
   `search_words_written`). The reading also writes up to 8 recruiter notes: how a careful
   recruiter reads this person's evidence against common requirement wording (a skill that
   covers one worded another way, what student or thesis work counts as, what a stated
   citizenship or permit means for nationality or vetting requirements), each naming the
   documents' words and what it reads as. Scoring shows them apart from the profile's facts
   and judges requirement checks with them, but a check is confirmed only by the profile's
   facts or the documents' own words, never by a note
   (`profile.comparison_facts`): the first part of each person's hiring brief, so the scoring
   rules need no examples from one person's field. A profile reading is used
   and kept only when complete (`profile.reading_problems`: at least one language and one wanted
   role, no entry holding several degrees or notes, and nothing lost against the last complete
   reading of the same documents and note by any model); otherwise it is asked for again, up to
   three readings, then that last complete reading stands in and the person is told. It also
   stands in when the provider fails the reading after its retries (an outage, no usable
   answer), not saved under the new key so the next search reads again; refusals that stop the
   whole search (key, credit, limits, an unknown bill) stop it at once. A language
   level estimated from the same written words ("basic", "fluent") keeps that last reading's
   estimate (`profile.keep_estimates`), so scores don't change between searches because a model
   did.
2. Collect independent sources in parallel. Each ad notes the search words that brought it
   (`FoundJob.found_by`): the words of the site requests that returned it, which word-query
   sources note as they read (`SourceContext.found`; a request for any of several words credits
   those the ad shows, else all), or, for lists read whole, the words its title (field words:
   also its text) matches. When the cards are made, every search word gets a row of what it
   brought (`wordyield.summarise`, table `search_word_yield`: jobs, jobs no other word brought,
   shown, good at 70 or more, best score), so words that find good jobs can be told from words
   that find none; noting them never costs a source its ads. The rows keep the documents and
   countries the words were for, and a word that found no job at all in each of the last three
   searches of the same documents and countries is replaced by words the person's AI writes,
   shown the words that found good jobs (`keywords.learned_words`, table
   `search_words_learned`): a dropped word stays out for those documents and countries, the
   words added are judged like the others, and an AI answer that fails or adds nothing new
   changes nothing. The employers' own career sites that job sites'
   copies link to (a Workday, Oracle, Greenhouse, SmartRecruiters, Pinpoint or SuccessFactors
   address of the job) and that Jobcu doesn't read yet are checked beside the later steps, the most linked
   first, at most twelve a search, on the readers the person uses (one whose site's terms restrict
   automated reading only for a person who accepted them; the employer look-up likewise reads a
   named employer's list to check it only on those readers, and doesn't open the careers page
   of an employer whose list it reads already unless that list was found gone); usable ones are read
   from the next search on, like the employers the person's AI finds (`employers.learn`). A site
   checked stays checked for a month, or a week when it only refused for now (`learned_sites`).
   One list is one list however an address writes it (`careers.list_key`: a Personio company's
   .de or .com address, an Oracle host's site names, an Eightfold company's list on its own host
   or Eightfold's): a list known under one address is neither learned nor read again under
   another, and the directory's entry wins.
   A newly found list is kept only when it is the named employer's: its address carries a
   distinctive word of the name or its initials, or its jobs (company, title or text) name it
   (`employers.named_in_address`, `named_in_texts`); the person's AI once gave an HR software
   maker's own careers page for the start-up it named, whose jobs would have shown under the
   wrong employer. So the employers read keep up with lists that move and with new employers, for free and
   without anyone updating the directory. On systems whose one answer lists every job (Workday's
   first page with its country filter, Greenhouse, Lever, Ashby, Workable, Teamtailor, Recruitee,
   Personio, Pinpoint) every directory employer is asked, also one not known to hire in the countries
   searched: an employer that starts hiring there is read from that day on. Systems read country
   by country ask only employers known there. Jobs already read from an employer's earlier
   pages or countries survive a failure later on. A partial list is reported as such, and a
   retry adds only listings the earlier pass did not return. If some sites time out and
   others ask for a human check, the report distinguishes the two.
   Career-title screening rejects only explicitly unrelated titles; unseen titles survive
   its preliminary request bound. Each batch of 150
   titles gets room for the model's thinking about every title besides its answer
   (`relevance.TITLE_ANSWER_TOKENS` on top of the effort's thinking room), so a batch isn't cut
   off and asked again. SuccessFactors sites,
   job sitemaps and employers' own list pages (`listpages.py`: a list page and the pattern of
   its job pages' addresses; a list whose page buttons have no addresses names its page
   parameter, `"pages": "page"`, and is read page by page while each brings new jobs; a link
   around a whole job card takes the card's heading as the title) list job
   pages without their ads, so of the titles there the
   search words miss, only jobs new on the list since its last reading (`listmemory.py`) are
   screened (on SuccessFactors, in a country searched); a page is opened only for a title the
   screen keeps (`load_details`). A sitemap listing each job in several languages counts it
   once, in the searched countries' ad language (`sitemaps.one_address_per_job`). Where a
   sitemap's job addresses speak of no job, the directory gives their pattern, whose first group
   names the vacancy in every language. Pages new on a list since its last reading are opened
   before older ones, as a sitemap may date every page to the moment it was written. Where the
   addresses name no title (BMW's, Porsche's: `"titles": false`), only the pages of jobs new on
   the list since its last reading are opened, dated by their first sight; a page without job
   data is read as text there (`jobpage.py`: the heading as title, a labelled place or the town
   above the title, the main text as the ad), only where the directory names the site's job
   pages and the address still names one after redirects. A job whose page gives no posting day
   takes the day its list gives, else its first sight on the list; one whose page names no
   place takes the text its list shows beside its link (the country only where that text or the
   employer's own countries resolve it). Merge proven copies
   and apply date, type, remote, country and dismissal rules before full-ad loading. A job
   leaves for its type only when the employer's own career system or the ad text says so (a
   job site's tag alone can keep a job, never remove it), and as remote only when no copy
   names an office among its places (`filters.leaves_for_job_type`, `filters.fully_remote`).
3. Apply location conditions and quick relevance. Recover full ads from matched copies, using
   the bounded-age text cache first, preferring permitted employer originals and retaining
   richer summaries after failed/incomplete reads. Recheck newly revealed objective facts.
4. Check fit, workplaces, requirements and travel; use sourced research where supported.
   `requirements.py` validates ad/profile evidence; `scoring.py` applies deterministic limits.
   `ai.base.unique_answers` folds identical replies and isolates contradictory rows by job ID.
   A missing, conflicting, out-of-range or inconsistent remote score gets one individual
   attempt. A valid answer for another job is saved before that retry. Conflicting online
   checks and missing checks with an address can be read once more from their own paragraph
   without repeating web research. An unresolved contradiction stays unchecked.
   For a batch, an employer address must occur in that job’s own notes and pass the source
   and destination checks. Only one supported URL can resolve conflicting addresses.
   A conflicting date is never borrowed from another reply.
   A job whose town nobody gave is scored first; only one that scores 50 or more
   (`jobplace.MIN_SCORE`) is looked up online, its town and full ad in one request, and a found
   town then decides the conditions about places (reference-city facts near it are looked up
   once, like those near the other workplaces; the cities the earlier round asked about stay
   listed, answered or not, so a missing fact is still said and retried). A job the found ad
   places in a country the person didn't search leaves as in another country, its card saying
   where the ad is (`jobplace.found_elsewhere`: a country code and towns outside the listed
   country, both).
   After full ads arrive, `workplace_memory.py` can restore sourced towns for thirty days
   when a copy ID, country, employer, title, source place and text are unchanged. A competing
   current location or disagreeing answers prevent reuse. A saved workplace always goes back
   through the current conditions and travel checks, including on late recovery. This adds
   no web research below the score threshold. Clearing search data clears the saved towns.
   The quick check reports every workplace an ad's title or opening offers when it names one
   besides the job site's town ("Standorte: Kassel oder Kiel"), the job site's own among them.
   A job whose ad (or the ad found online) names several workplaces far apart ("Bristol,
   Filton or Derby") is checked at each one (`travel.job_sites`: one view per town, up to four,
   with its own journey): it fits a condition about places when one of them does, and its card
   names that workplace. A job site's town against one other town in the ad is a contradiction
   instead, and waits to be confirmed. A short aggregator listing can have a plausible city
   but a different workplace. When the vacancy URL path and its own sourced research notes
   agree on a different single town in that country, the journey returns to pending even
   for nearby towns. No link is followed for this check. A later employer page can resolve
   the town. Both kinds of listing keep their scores.
   The profile states work rights per country once (now, and whether they last); scoring only
   reads an ad's right-to-work clause and code compares the two (`scoring.work_right`).
   Validated batch outcomes survive failures in later batches.
5. Build ranked cards and job memory. `jobstore.finish_search` commits status and the final
   snapshot together. Failed/stopped attempts retain available raw candidates and reports even
   before ranked cards exist. A save failure remains visible and preserves prior saved data.
   A new search with candidates writes a private SQLite checkpoint after filtering,
   before scoring, at the first finished scoring batch and online check, periodically
   as answers arrive (25 jobs or a minute), after each stage and after late results. The snapshot and candidate pool
   are saved together outside history. The final status transaction removes the checkpoint.
   At startup only the newest unfinished initial search can be recovered, and only
   if its saved data validates. No completed result can be replaced. Recovery restores a
   stopped search and never starts a provider request. Clearing search data also clears
   these temporary records.
   Stop, once jobs are scored, ends the remaining scoring and online look-ups and builds the
   cards from what is done (status `stopped`, with results); "Retry incomplete checks" finishes
   the rest. Before any score exists, and when corrections to a finished search are stopped,
   the attempt ends without new results and can be continued or repeated. When the AI
   provider refuses for money (a monthly spending cap reached, credit used up, a daily
   allowance spent: `AIQuotaExhausted`) before the cards exist, the saved attempt waits for
   the provider: every ten minutes one small connection test asks again (a refusal costs
   nothing), and once the provider answers the search continues by itself, for a day, unless
   another search starts or the person continues it first (`SearchManager._waiting_until`;
   the wait goes on after Jobcu restarts).
   The result lists of the last 90 searches are kept; older ones are deleted only when a new
   search starts (`jobstore.make_room_for_a_new_search`), so the latest list stays until then.
   Job memory, saved cards and the person's marks are never deleted this way.

The duplicate-removal, full-ad, location, scoring and online-check stages have distinct progress
states. An interrupted stage differs from an unstarted stage. Source retries are summarized
per host while private diagnostics retain individual waits. A source's final report determines
whether its collection was partial.

**Edit** reapplies corrected conditions to a saved pool without collecting all sources again.
Explicit continuation retains an interrupted search's identity, window, inputs and completed
work. Missing details can still need permitted source reads; incomplete AI work uses current
settings/limits. An uncaptured search does not gain a retroactive capture. Continuation timings
cover that continuation, while usage is cumulative.

## Evidence, identity and scoring

- Original full ads are preferred. Summaries, clipped text, unknown dates and unchecked
  requirements remain labelled; absence of a requirement is not evidence it is satisfied.
- Duplicate identity uses source/requisition identifiers and supporting evidence. One source's
  copies with the same link, title and company are one ad even under two of its IDs (JSearch
  gives some ads two). Distinct requisitions remain separate despite similar names/templates. Ambiguous copies cannot share
  saved/applied/dismissed state solely through title similarity. Duplicates are looked for
  twice: in what the job sites' lists give, and again among the jobs worth a closer look once
  their full ads are read (`dedupe.same_jobs`, `search._join_same_jobs`), because an agency's
  ad counts as another site's copy only when the texts match and some sites list an ad without
  its text. A job that joins another gives it its copies and is scored once. The same ad under
  a shorter and a longer employer name is one job when place, title and text agree, and one
  ad under two titles is one job when its long text is word for word the same and the level
  words agree, whether or not a job site marked its copies as the whole ad. One ad for
  several towns written two ways (every town on one site, the first and a count of the others,
  "Dortmund (+ 9 weitere Standorte)", on another) is one job when a town either lists is near
  one the other lists and the full texts are practically the same (`places.towns_named`,
  `dedupe._same_ad_listed_apart`): each location alone reads as another town. One ad
  listed for several towns stays a card per town, each naming the others
  (`dedupe.same_ad_elsewhere`, card field `same_ad_in`). Recruiters offering what may be one
  client's vacancy stay separate cards too, since their texts differ and the client is rarely
  named; each card names the others (`pipeline.same_vacancy_posters`, card field
  `same_vacancy_posters`) and says to apply only once: titles one within the other from three
  or more companies, or one title from two of which one recruits for a client (its ad says so
  or its name is a recruiter's), in the same town on the same day; one company under two
  names is one poster. A career site's listings of one
  vacancy in several languages are one job (`FoundJob.source_context["requisition"]`: the
  site's own vacancy number, or the shared untranslated ad), and the search keeps the version
  the person reads best (`pipeline.prefer_language_versions`).
- Original publication/closing dates and job memory distinguish fresh jobs from reposts. A job an
  previous search already assessed skips repeat scoring. At display time `overlap.py` combines
  results of matching searches by the saved posting dates, including genuine reposts. Newer
  decisions take precedence over earlier ones. Dismissals, closures, excluded routes, verified
  dates and location checks still apply. The view never writes carried cards to history or
  extends a posting window by the time it was last displayed. A later employer publication
  that is newer than the last assessment across all dated copies can qualify immediately,
  even with a low previous score. A job listed
  only while its place was still being checked, or without a score, is judged again when it
  comes back (`jobstore.first_assessed`), so an unfinished check never hides a job for good. "Posted within" is strict: an ad dated before the window is
  too old, also from sites that list ads days late (they look further back only to find
  reposts). A job Jobcu showed at least a week before and really posted again inside the window
  is assessed again like a new job (today's ad, places, links and score) and listed with a
  "Reposted" label, when its earlier score was at least 55 and the person hasn't applied or
  marked it Not interested (`search._reposts_to_assess`). A job Jobcu has never shown, which the
  employer's own career site lists from before the window while another copy (a job site's, or
  the employer's listing made again) is dated inside it, was posted again and is still open (the
  employer's list was read today): it stays up to 30 days (`filters.MAX_RELISTED_AGE`), with the
  employer's page as its main link, no "New" badge, and "employer posted X days ago (<day>)"
  (`filters.first_posted_by_employer`). Re-listed postings older than 30 days leave, while good
  jobs reposted inside the window within 30 days still appear clearly labelled as reposted. Direct
  employer and ATS pages found online
  are politely verified via `onlinepostings.py` (following robots.txt and never visiting
  middleman/pay-per-click job boards or `applylink.NEVER_READ` sites) to read real posting dates,
  closing dates and structured job data. Each redirect gets a fresh check of its destination,
  source permissions and robots rules. A failed page leaves the job and other checks intact.
  `livepostings.py` checks quoted dates against just that job's research notes. An employer's
  own date takes precedence. A page listing several different vacancies or contradicting the
  job's title or country supplies no deadline, age or replacement ad. The final scoring pass
  checks late employer titles for leadership roles, carries over a journey to the same workplace
  and checks a changed workplace again. `jobidentity.py` remembers canonical vacancy URLs across
  searches. Numbered employer vacancies get those keys when first saved, so a later copy
  with a reworded title can still match. Differences in tracking on a verified page do not
  count as different requisitions. Real requisition IDs still take precedence over a shared URL.
  A job site's older copy alone still proves a job old:
  sites list ads late and date them again. Saved results follow the same rules when opened.
  Modification timestamps and sitemap lastmod do not establish an original posting date.
  A date given only as a day is the whole day where it was written. A country's job service
  writes days in its own time zone (the Bundesagentur, service.bund.de, NAV, Le Forem, Werken
  voor Nederland, Reed, jobs.ac.uk, Teaching Vacancies): such a day is stored at that zone's
  noon with its offset (`freshness.day_at`), and the day's own bounds decide, so a 24-hour
  search started just after midnight doesn't show the day before yesterday's ads. A day whose
  zone is unknown (an employer's career site may run on another continent's clock) is stored
  at noon UTC and gets three hours either side, enough for every European zone; so does a day
  in a zone at UTC+0 (the UK and Ireland in winter), which can't be told from it.
  A career site whose job pages give no date is dated by its own list (`listmemory.py`): Jobcu
  remembers when it first saw each job of a list it reads whole, and the reading before, each
  as of the search's start (`SourceContext.started_at`), not the minute the list came. A job
  that appeared between two readings at most a day and a half apart was posted on the day it
  was first seen (day precision); one listed since before the window began is older than the
  window, so it is an older copy that can show a job site's fresh copy to be a repost; a list's
  first reading, a first sight after a longer pause and a list that is mostly new at once
  (renumbered) date nothing, and those jobs stay "Posting date unknown". A job first seen after a
  longer pause is still new on its list (`listmemory.is_new`): career sites send the titles their
  search words miss to the person's AI only for new jobs, and searches days apart must not make
  every new job look old; its page, or the window check after the full ads, dates it.
- A board's introduction followed by a reference to the original ad, without a
  requirements section, is checked as a summary even if it is long. A forwarding link from
  FreeHire counts as a board link for the employer lookup. The redirect stays unopened.
- Full-ad facts replace unsupported summary assumptions. Grounded mandatory requirements and
  known blockers constrain scores; unknowns remain explicit.
  For newly scored eligible full ads, `recheck.py` first revalidates retained proposals
  locally. If quotes supporting a verdict still fail validation, or comparisons of one
  requirement conflict, one focused comparison can repair them. It must preserve the
  requirement name and any verified ad clause. A missing fact or ordinary uncertainty
  triggers no request. A service failure stops the queue. No site is queried.
  A years-of-experience limit needs
  the ad's own words stating an amount (`scoring.years_stated`): "strong experience" is none;
  a number from an online look-up needs such words in its own notes (`scoring.years_grounded`).
  The minimum must match the quoted amount, including the low end of a range. Research
  replaces the amount and its quote together. Qualitative wording such as "several years"
  is shown with Jobcu's estimate. Low-scoring jobs are retained.
  A requirement check counts as met or not met only with the ad's words and the person's own
  words, both found as written (`requirements.ground`); punctuation between words doesn't count
  on either side, as a PDF's text glues list bullets to words.
  Scores express fit under the rubric, not hiring probability.
- The role points also bound the total (`scoring.LIMITS_ROLE`): 30 and 45 for the two lowest
  bands, 51 rising to 60 inside the "related job" band (18-27 points), none from 36. Below 28
  points such a maximum is what the job reaches with every other part full, and the share of
  points it lacks elsewhere comes off it too (`scoring._role_limit`): a related job asking for
  far more experience, or a language the person lacks, ranks below one at their level, and the
  card says "other gaps lower it further". The research gate works the maximum out with the
  proposed place points (`scoring.evidence_priority`). From 28 points the maxima are close to a
  full job's total, which already counts the other parts; measured without AI calls on the
  labelled ads (clear pairs ordered better, far more scores within their judged range, the top
  ten unchanged). Inside the 28-35 band the maximum is 80 up to 30 points and rises
  with every point from there (83, 86, 89, 91, 93), so jobs close to the person's work don't
  all show one number and the closest come first; the card says which it is (a neighbouring
  specialisation, close, very close). A role held down because a central requirement isn't
  confirmed by the person's documents reaches 86 at most (`LIMIT_ROLE_HELD`) and says so.
  Measured without AI calls on the saved runs of the labelled ads; no score falls. Ramps at
  the lower band edges and no maximum at all in the band were measured and not adopted. The
  rubric text still names 80 to the AI: unchanged wording keeps its points as measured.
- Languages (`scoring.judge_languages`): a must-have language one level above the person's gives 8 of 15,
  two or more give 0 and limit the total; a wished-for language costs a little (12 of 15). An ad written
  in a language the person speaks below working level counts that language as the language of the work
  when it names it only as a wish or not at all (low points, no limit), unless the ad requires another
  language at working level: then the work is in that language and the ad's own is a plus.
- A UK card without the sponsorship deduction says why: the ad's own offer, quoted
  (`scoring.sponsorship_notes`).
- The role part grades closeness to the person's own specialist field (their technical areas),
  not only to their discipline: application or test work in that field is the same kind of role
  with a gap, the same work for another specialisation is a related job. An entry route (an ad
  that explicitly hires juniors or recent graduates, or a structured graduate or trainee
  programme) counts the discipline instead for an early-career person, since the employer
  teaches the specialisation; sales, other professions, technician, field-service and
  apprenticeship or internship roles are not lifted (`scoring.ROLE_RULES`).
- Matched employer-original application links are preferred. Explicit unusable-link exclusions
  can use another verified copy; opaque redirect destinations are not guessed or bypassed.
- The employer's own posting from its career site: before the full ads are read, a job still in
  the running that only job sites listed, of an employer Jobcu reads on a system with its own
  title search (the list's own search on Workday and Oracle; on SuccessFactors the whole list the search read,
  whose addresses name every title), is looked up there (`employerpostings.py`): the site's
  search for the title, the full ads of the closest titles in the job's country (at most three), and the first that
  the duplicate rules take for the same job (company, place, title and matching text) joins it
  as its employer copy. Workday lists are read newest first and stop at the first page older
  than the window, so a job such an employer posted weeks ago and a job site listed again came
  without the employer's link, full ad or date; with its posting it leads to the employer's page,
  is scored on the employer's ad, and an older posting makes it a labelled repost. Same public
  list, polite client and request budget as the search; no job site is asked and no AI.
- When a verified direct employer page brings the complete ad after its summary was
  scored, `search._score_verified_originals` asks for a full assessment after the date
  and location exclusions, including in the late pass. Only an eligible summary with
  readable, complete new text qualifies. A rejected quote, missing checks, or a lost
  confirmed blocker leaves the earlier assessment and a warning. A normal edit
  cannot keep retrying a failed assessment. The explicit retry action can reopen it.
- A Workday ad behind a human check (never passed) is read from the employer's own career site
  when the directory names that site's job sitemap (`Employer.ads`): the page whose address names
  the same vacancy number, taken only with the job's title and a full ad; its date only when
  earlier than the list's (`WorkdaySource._from_own_site`, `sitemaps.job_pages`). Hosts or
  shared servers already refusing requests skip redundant Workday detail requests and fall back
  immediately without spending request budget. Workday's list reader also remembers each site's
  country-filter IDs locally for 14 days (`workday_facets`, migrations 33–34, self-healing on empty
  or error responses and still checking unfiltered page 0 when a searched country is absent so
  new countries are discovered on day one), interleaves employers round-robin across Workday
  shards (`wd1`, `wd3`, `wd5`, ...) with `parallel = 6`, and defers temporary human-check
  retries into a background thread (`Collected.pending_retries`) so filtering, details and
  scoring run immediately during the retry wait and fold late-recovered jobs into the final
  results. While a retry is pending, the preliminary view keeps each unsaved card
  separate. The zero ID marks it as read-only and cannot establish a shared identity.
  Confirmed aliases of saved jobs share one card. In preview, results, history and marked
  lists, `assessments.py` checks all five parts, limits and deductions before resolving
  different scores. It prefers a checked location, complete scoring evidence and the full
  ad, then agreement and the original record. It keeps one set of reasons and all available
  links. Conflicting countries, mandatory limits or deductions block a combined score.
  The original snapshots remain intact. Display and repair require no AI request.
  Opening or reporting a link on that card
  requires its exact URL on a saved copy in the same confirmed group. Otherwise,
  for a person who uses FreeHire, FreeHire's copy of the same vacancy (one request: the title in
  the job's country; the same address, or the same employer and title; only a copy read from
  Workday itself or from another of the employer's own career systems, as FreeHire's source list
  names them, with a whole ad) gives the ad, at most 60 times a search
  (`WorkdaySource._from_freehire`, `freehire.same_ad`).
- Direct links: the employer's own page (an employer source's page, a supplied employer address, a
  page of an employer's application system, or the employer's posting found online) is marked
  `direct` and opens as it is. When full-ad research (`jobplace.py`, using `scoring_effort`) already
  finds a confirmed employer posting URL in the provider's web sources (passing `livepostings.usable`),
  it records `JobGroup.link_from_web` immediately so `livepostings.py` skips re-searching that
  vacancy. Any remaining good job (60 or more) whose links all lead through job sites gets
  the employer's page of that vacancy looked up online during the search (`livepostings.py`;
  never another job site or a careers index; no job link is visited). An address is kept only
  when one of the provider's sources names that page, or the provider's web searches returned it
  (OpenAI and the ChatGPT plan list every page a search returned, `ResearchReply.search_results`:
  an answer may name an address without citing it). A source listed only as the provider's own
  link to a site (Gemini's Google redirect links) names no page; Jobcu never follows it to learn
  where it leads (Google's grounding terms). The log counts per look-up the postings kept, why the
  others weren't, the sources that name no page and the pages the searches listed, to measure each
  provider's yield.
- A click on another site's link reads that one page and sends the browser straight to its single,
  clear apply link on another site, skipping sites that only repeat an ad. Searches never do this:
  those links can be paid per click. Sites that forbid reading or refuse it keep their link, and
  so does anything unclear: a way on into another ad-repeating site, or a same-site address with
  a query (it can carry a token made for Jobcu's visit; trabajo.org's opened a blank page)
  (`applylink.py`). A page that plainly can't take the application (gone, 404/410; taking
  applications only from people elsewhere; or only through CV-Library) is explained instead, with
  the company's own website when a job site named it (`FoundJob.employer_site`, kept from
  JSearch) and a web search for the job; a card whose only link takes applications from
  visitors in one country carries both links too. Only a CV-Library route leaves the list (marked unusable like one the
  person reports): a job is never dropped unless it is certainly dead or CV-Library.
- CV-Library links never count as a job's link. Pages that take applications only from visitors
  in the UK (Learn4Good's UK pages: a limit of the site, not the job) come last; for a good job
  with nothing better, the person's AI looks for the employer's own posting online, kept only when
  the provider's web sources list it and it isn't a site that only repeats other sites' ads
  (`livepostings.py`), and the card adds a web search for it. A source that is only the
  provider's own link to a result names no page and confirms nothing, also when the answer names
  that very link; such a link is never shown as a job's page (`applications.search_link`, also
  for cards saved earlier). Once a look-up's sources all name no page, or a look-up that named
  addresses lists no page at all, the search stops asking that provider for postings and
  remembers it for two weeks, so no web searches go to look-ups that can't be confirmed; the
  search's notes say so.
- The job memory knows a job by its source IDs, then by employer, title and town (the town its
  location names, whatever the wording). When several remembered jobs share that name, none is
  chosen and no saved state is shared, but the job counts as shown before if one of them was
  shown with its score. A single town Jobcu found itself, in the ad's text or online, counts as
  the job's town too (`jobidentity.found_town`): a job whose site names only the country, or a
  neighbouring town, is recognised as shown before once that town is found, before scoring where
  the ad's text names it and after the online look-ups otherwise
  (`search._shown_before_in_found_town`), and follows the same rules as one recognised when the
  search began.
- Saved owner/legacy ratings are protected from automatic replacement. Optional review results
  are stored separately from production scores.

## Locations and travel

`location.py` interprets geography and classifies conditions. `places.py`, `placenames.py` and
public GeoNames assets resolve places/postcodes. Districts and similarly named towns are not
interchangeable. Villages (`villages.csv.gz`) count only when a piece of a job's location is their
whole name, are never reference places, and a name several far-apart places share is left out.
Job-specific workplace evidence can contain multiple alternatives. At source-collection time,
`location.collection_places` widens named cities that participate in a travel/distance (`near`)
condition to the full straight-line reach `travel.py` uses (and derives collection cities from
pure-named `near` anchors when omitted from `plan.places`), without altering what the UI displays;
`sources/matching.search_places` queries point-radius boards (Adzuna, Reed, Bundesagentur)
country-wide and filters locally whenever a country has a region, several named cities, or a wide
radius (`> 80 km`), avoiding per-city query multiplication and cap exhaustion. `matches_places`
keeps bare-country, multi-workplace (`names_more_places`) and reachable-region listings so full
ads can resolve the real town (`filters.fails_named_places` checks resolved towns when no `near`
condition covers that country). Pure-named `near` conditions covering a subset of searched
countries scope `Condition.countries` to those countries so per-country travel conditions never
exclude jobs in other searched countries.

Reference-place facts and journey confidence remain separate. Research requires relevant
sources, supported quotes, the correct geographic scope and comparable units. Local CSV
calculation preserves original rows/provenance. Missing or inconsistent facts stay unchecked.
Reviewed reference sets match the exact interpreted fact, or the unchanged request they were
reviewed for when it holds exactly one looked-up reference fact, so a different provider's
wording keeps them; edited plans use exact matching only. A set that also holds its reviewed
question in words (`fact_text`) serves a reworded request too, once the AI has judged that the
request's one fact asks the same question (same measure, comparison, reference and thresholds;
`reference_sources.same_question_sets`, one careful request per wording, kept); the search's
notes say so. Verified city facts are kept per request (90 days); a reworded request reuses
those of the person's earlier wording in the same way when that wording knows cities the new
one doesn't (`reference_places._reuse_earlier_wordings`: earlier wordings come from the plans
of saved searches; the judgement is the same, kept per pair of wordings), so rewording a place
text doesn't send every known city back to research. A table row printed in the indented
block under a city's reviewed label (such as a city total after its constituency rows) counts as
that city's only when the quoted row appears nowhere else on the page.

Screening sees the person's education, seniority and unticked job types: clearly
lower-qualification roles and titles that are only an unwanted job type are left out before
scoring. Seniority differences within a profession still reach careful scoring.

Travel can use Maps or labelled AI estimates. Unless a city centre is explicitly requested,
public transport asks for the main station nearest the job (`data/stations.csv`, covering major
towns across all 27 rail-served supported countries; the centre where none is listed), then,
within twice the limit, the calculated edge and next main station, then,
within 1.5 times the limit, the best two of those at two later departures. Other modes sample the
edge and centre. The fastest usable route counts; this is not the fastest possible journey from
every district. Google's transit duration holds no wait for the first vehicle, but it is the
journey arriving first after the time asked, so a slow one can hide a fast one. Failed/incomplete
samples are not proven no-route results. Attempted matrix elements count before each request, including
retries. Cached/earlier routes survive later failures; persistent quotas stop the affected path.
Journeys depart next Wednesday at 10:30 local time, counted from the search's start while that
departure is at least six hours ahead (`travel.DEPARTURE_MARGIN`), so a correction later that day
and a twin search after midnight ask for the same journeys; otherwise from the moment of asking.
Only cities whose looked-up fact qualifies are destinations a job can fit through. When none of
them fits, the cities in reach whose fact is still unknown are measured too (Google Maps only,
never an AI guess; nearest first, the same twice-the-limit stop): one over the limit can't make
the job fit whatever its fact, so a job over the limit from every candidate city is decided now,
and one within the limit keeps it waiting, named on its card. A job site's map point can lie
outside the town its ad names, where nothing stops (Adzuna's points 2-10 km out of town): when
Google Maps finds no journey at all from such a point, the centre of the named town is measured
instead, city by city as from any town (`TravelMeter._from_named_towns`, `travel.measured_from`),
and only a town with no journey rules the job out.

## AI providers, usage and recovery

`ai/client.py` is the sole AI entry point. Native adapters support Anthropic, Google, OpenAI
and Xiaomi. Custom endpoints support Chat Completions, Responses and Messages with explicit
reasoning controls; hosted research is separately configured. OpenRouter is its own choice: the
Chat Completions adapter at OpenRouter's address with the selected effort, sent as its documented
`reasoning` object, so it needs only a key and model. Requests through a router (OpenRouter) ask only for hosts that neither keep nor train on request data and that honour
every requested parameter; without a schema-capable host they fall back to plain JSON, never
to a looser data policy. Some hosts serve a JSON format with reasoning off while accepting the
request: a router answer that reports no reasoning is asked again with the format in the prompt
only, which is kept for that model if it reasons there. `model@host` pins one serving host without fallback. Defaults remain medium. A provider without a literal medium control
exposes its mapping/uncertainty rather than silently disabling thinking. Native keys stay on
their native host.

A subscription plan can replace a paid key ("My AI plans", `settings.PLAN_PROVIDERS`). The
ChatGPT plan (`ai/chatgpt_account.py`, `ai/chatgpt_adapter.py`) follows OpenAI's Sign in with
ChatGPT flow for open-source apps on the person's computer: the browser signs in and approves
Jobcu, which registers itself once per ChatGPT account (`dynamic_agent_client`, PKCE, state and
nonce, a lasting random host ID). The return address is Jobcu's own server at
`http://127.0.0.1:<port>/auth/callback` (`chatgpt_api.py`). The ID token is checked against
OpenAI's published signing keys (issuer, audience, expiry, nonce) before anything is saved, and the
plan is used only when the granted scopes include `chatgpt.tokens.use.direct`. Tokens live in
`chatgpt.json` in the data folder (owner-only, written atomically); an access token is renewed five
minutes before its hour ends, and renewals take turns through a lock file, since each one replaces
the refresh token. Requests are the Responses API with `store: false`, streamed, with the input as a
message list and without `max_output_tokens` or `max_tool_calls`, which plan usage does not take;
web searches bring back the smaller page context (`search_context_size: "low"`), since found pages
count toward the plan's usage (measured: half the input tokens, same answer), and list the pages
they returned (`include: web_search_call.action.sources`; a service that refuses the option is
asked without it from then on); a stream whose final
event lists no items is read from the items it streamed (`openai_adapter._create`); the token goes per request to `api.openai.com` only, never with an organisation or project from
the environment, nor beside an `Authorization` header set in `OPENAI_CUSTOM_HEADERS` (the OpenAI
library sends one in another letter case alongside, which could carry a paid key). A token
OpenAI refuses early is renewed once. A plan's usage limit
(`subscription_sharing_usage_limit_exceeded`, also inside a stream) is an `AIPlanLimit`: the search
stops and waits for the plan, as for a spending cap, and the page offers "Manage usage". Plan
usage costs nothing in Jobcu's estimates, is outside its money and token limits and free
web-search shares, and online research stays on the plan: a plan provider never has a separate
research provider, so no step mixes a plan with a paid key. A second registration of the same
ChatGPT account replaces the first (whose access is revoked), so each account is listed once.

The Claude plan (`ai/claude_code.py`, `ai/claude_plan_adapter.py`) runs the person's own,
unmodified Claude Code: Anthropic lets no app sign in to Claude or use a plan's credentials, but
an end user signing in to the unmodified Claude Code binary with their own subscription is
allowed, also where another program runs it, and `claude -p` signed in with a plan draws from the
plan's limits (Anthropic's "Legal and compliance" page and its help article on the Agent SDK with
a Claude plan, read 2026-12-02 and 2026-12-06). Jobcu finds `claude` on the PATH or where
Anthropic's installer puts it (a Windows npm shim is refused: cmd.exe can change arguments), never
installs, changes or ships it, and never reads its sign-in; the person installs it and signs in
through Claude Code's own `claude auth login`, and Settings checks it without an AI request
(`--version`, `auth status`, and `/usage` for the plan's meters and whether extra usage is on;
`claude_api.py`). Each request is one run, `claude -p` with `stream-json` output, Jobcu's
instructions from a file in place of Claude Code's own (`--system-prompt-file`), the prompt on
standard input, an empty folder, none of the person's settings files, MCP servers, connectors,
skills, memory files or saved history, and refused tools never asked about (`--setting-sources ""
--strict-mcp-config --disable-slash-commands --no-session-persistence --permission-mode
dontAsk`). Structured answers get no tools and Claude Code's checked schema answer
(`--json-schema`, `structured_output`); research gets web search and web fetch only, the
request's search budget also as Claude Code's own cap (`CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION`),
and every page a search returned or fetch read counts as its source (citations: none). Nothing is
paid: the run's environment loses every `ANTHROPIC_*` and `CLAUDE_*` variable except Claude
Code's own folder, the plan's own token and what reaching Anthropic needs, and looks up Anthropic
profiles in an empty folder; a sign-in other than a claude.ai login or the plan's token is refused;
a run whose `init` event names any API key source or fast mode is stopped; Fable models and
`[1m]` names are never sent (on some plans Fable bills usage credits, which `claude -p` does
without asking), and fast mode stays off (it always bills credits). A `rate_limit_event` that
rejects, or Claude Code's "hit your ... limit", is an `AIPlanLimit` that also holds back every
later run until the reset; a warning near the limit while extra usage is on keeps that answer and
pauses until the reset, before Claude could bill credits; a request already counted as extra usage
stops the run at once. An "authentication failed" while Claude Code still reports a plan sign-in
(another Claude Code renewing it) is asked again; one without a sign-in says how to sign in.

The Gemini plan (`ai/antigravity_cli.py`, `ai/gemini_plan_adapter.py`, provider `gemini_plan`) runs
the person's own, unmodified Antigravity CLI (`agy`): Google allows no unlisted app to sign in
directly to a Gemini plan (its 30-day Google AI Ultra third-party pilot through 2027-01-09 covers
only its listed apps and excludes Google Search grounding), and its Antigravity Terms
(antigravity.google/terms) and FAQ (antigravity.google/docs/faq), read 2026-12-02 and re-read
2026-12-15, forbid reusing Antigravity credentials in other software, modifying the runtime,
repurposing the harness as a raw model proxy for an external agent loop or inference backend, or
sharing entitlements, while explicitly permitting the unmodified CLI in headless mode (`agy -p`)
and calling it as a tool or subagent from another harness (violations may suspend Antigravity
access with an appeal path and do not affect the broader Google account). Jobcu finds `agy` on the
PATH or where Google's installer puts it (refusing Windows script shims), never installs, modifies
or ships it, and never reads its credentials; the person signs in with `agy login` in a terminal,
and Settings checks it with zero AI requests (`--version`, minimum 1.5.22; `login --status`,
requiring a `Google OAuth` sign-in; `usage --json`, requiring personal quota meters, which rejects
Gemini API keys and pay-as-you-go cloud projects; `gemini_plan_api.py`). Every run strips
`GEMINI_*`, `GOOGLE_*`, `AGY_*`, `ANTIGRAVITY_*`, `VERTEX_*` and `CLOUD_SDK_*` environment
variables, passes a temporary `--settings` file (never saved to disk) setting
`"modelProvider": ""`, `"useG1Credits": false`, `"agentMode": ""`, `"allowNonWorkspaceAccess":
false`, and `permissions.deny` on `read_file(*)`, `write_file(*)`, `command(*)`, `mcp(*)`,
`read_url(*)`, `execute_url(*)`, and `download_url(*)`, runs in an empty working folder with
`--sandbox` and `--disable-slash-commands`, verifies `init.permission_mode` fail-closed, sends the
prompt on standard input via `--input-format stream-json --output-format stream-json` (safe under
Windows' command-line limit), runs one request at a time (`max_parallel_requests = 1` on
`ProviderAdapter` plus a module lock), and deletes each saved thread afterwards with
`agy conversations clean --yes <id>`. Only single Gemini models are listed or accepted (collapsing
`-low`/`-medium`/`-high`/`-xhigh` variants onto base model IDs; Orchestrator and third-party
partner models are excluded). Structured answers use `toolPermission: "strict"` and ask once for
plain JSON matching the compact schema without `--json-schema`, checking the parsed JSON against
the schema shape locally and falling back to `--json-schema` (`structured_output`, combining usage)
only on mismatch: on `agy` 1.5.31 (2026-12-15), unconditional `--json-schema` adds a second turn
that re-emits the full JSON payload (doubling visible output tokens and latency). Research uses
`toolPermission: "request-review"` so `search_web` can run while local/browser/MCP/`read_url` stay
denied; sources come from `tool_info.output` when present, and where `agy` omits `tool_info.output`
after a completed `search_web` call (as in 1.5.31), only signed Google grounding redirect links
(`vertexaisearch.cloud.google.com/grounding-api-redirect/...`) in the reply are taken, never
ordinary URLs from prose (`livepostings.names_no_page` also treats any `applications.search_link`
as naming no page, so direct-posting look-ups skip cleanly after one check, like the native Gemini
API). Because `agy` reports `input_tokens` excluding `cache_read_tokens` and `output_tokens`
including `thinking_tokens`, total input is `input_tokens + cache_read_tokens`. On a quota error,
Jobcu refreshes `agy usage --json` (zero tokens) and pauses further runs until the exhausted
bucket's reset time (`AIPlanLimit`); search start and end log the Gemini plan's meters alongside
Claude plan's (`search.log_plan_meters`).

Google Flex is an explicit choice for the same Gemini model at half the token price.
A request Google refuses for capacity before accepting work (a 503 "high demand", or in background
mode an interaction that fails at once without generating anything) is retried with backoff (30 s,
then 60 s) and then sent at the normal tier. Flex work Google accepts and then stops without an
answer (cancelled, failed after part of the work, e.g. a web look-up after some searches, or
"not found") goes once at the normal tier, and what the stopped part used is recorded as of unknown
cost; otherwise one stopped look-up would read as an outage after paid searches and stop every
later online check of the search. Other failures around accepted Flex work (a lost connection while
waiting) follow the normal retry rules. Repeated Flex failures move the search to normal
processing; every ten minutes one request tries Flex once more without waiting (a refusal
generates nothing and costs nothing), and Google taking it puts the search back at half price.
Usage records the served tier as `<model> (flex)`, priced at half the normal row unless a Flex
row exists. Connection tests use the normal tier.

Google's Batch API takes the work that can wait when Flex is refused (`ai/gemini_batch.py`). Flex
uses Google's spare capacity: on 2026-11-28 Gemini 4 Hydrogen's Flex was refused at every attempt
and in every way of sending (Google answered 503 "high demand" within 0.2 s), while the Batch API
answered the same model in about two minutes, also at half price. So the first Flex refusal of a
bulk structured request (`BATCHABLE_STEPS`: `quick_pass`, `scoring`, `requirements`) sends it into
a batch job instead (no waiting for Flex, no normal price), and the search uses Batch for bulk
structured steps until Flex is tried again ten minutes later. Serial single-request steps
(`profile`, `location`, `search_words`, structuring after staggered web look-ups, travel
estimates) still try Flex when it is available, but when Flex is refused they pause Flex and go at
the normal price instead of stalling minutes each in one-request Batch jobs. A job
gathers the requests waiting at that moment: `AIClient` lets up to `WAITING_AT_ONCE` requests wait
for batch answers outside the usual `PARALLEL_REQUESTS`, and `in_parallel(can_wait=True)` (title
checks, scoring, requirement checks) starts that many items while the provider batches, so a
step's requests share a few jobs. Web look-ups keep the Flex rules above. Each request's answer is
matched by a key in its metadata and recorded as `<model> (batch)`, priced at half the normal row;
a refusal or a cut answer comes back with its bill and is handled as on the normal path. The
answer's format goes as Gemini's own schema (`response_schema`, properties in order): a batch
request ignored the same format sent as JSON Schema (2026-11-28), while plain requests follow both.
A request the job didn't answer goes the normal way. A job whose every request Google refused is
sent again once a minute later (for a quarter of an hour on 2026-11-28 Google refused every batch
request, plain ones included); refused again, or refused for the model or request form, or still
unanswered after an hour (Google's target is 24 hours), Batch ends for the search: its requests go
the normal way, so a search always finishes. Batch stores requests and answers at Google until
the job is deleted, like a recoverable request, so it runs only with Flex and request recovery on;
the job is in the recovery journal while it runs, Stop cancels it, and a job a closed Jobcu left
behind is cancelled, its answers' bill recorded and the job deleted at the next start. A create
whose answer was lost is looked up by the job's unique name before anything is sent again. Flex runs only with request recovery: a
preempted Flex stream is otherwise an ambiguous dropped connection. Both need the event path,
which serves the Gemini models listed in `ai/gemini_events.py` (`EVENT_MODELS`); a model not
listed there is sent the older way, without Flex or recovery, at the normal price. A new model is
listed once the live API has answered it over that path.

An optional monthly free-search allowance (`limits.free_web_searches`) gives each search a
share of the research provider's free searches left in its billing month (Pacific time for
Google), spread over the remaining days at the person's searches per day; past the share Jobcu
looks nothing more up (it neither pays nor asks), and the smaller of the share and the per-search
limit applies. Cost estimates (Search details, the month against its limit, the usage page)
price only searches past the allowance: each billing month's free searches are used up in the
order the requests were made, by every step and search (`UsageLog.free_searches`); Google's bill
showed a search's 351 searches under its free search item at nothing, where the estimate had
priced them. Every research request carries its own search budget (2 a job for look-ups): as a
native cap where the provider has one (Anthropic `max_uses`, OpenAI `max_tool_calls`, MiMo
keywords) and, for all, said in the request (`client.with_search_budget`), since Gemini's search
tool has no cap. The budget is counted in queries, the unit providers bill: one search step can
send several. A provider that searches past it is logged with its search steps.

Native Anthropic requests stream and use only the final message: a streamed answer starts at
once, where a silent plain request was cut by a network idle limit at 60 s. A broken stream keeps
its reported usage as a lower bound; an error event inside a started stream is classified by its
error type, and an unreadable stream is invalid output, not a bad request. OpenAI (Responses)
and OpenRouter (Chat Completions) requests stream the same way; their usage arrives with the
final event, so a stream that breaks after it began is recorded as work with an unknown bill.
Other API addresses keep plain requests: a service's streams are not assumed to report usage.

Structured answers require completion/refusal checks and schema validation. Repeated per-search
prefixes (profile, documents and location plan across scoring, quick-pass and title-screening
batches) pass through `AIClient.generate(..., prompt_prefix=...)`, marking an explicit ephemeral
cache breakpoint on Anthropic Messages endpoints while preserving prefix identity for OpenAI and
Gemini automatic prompt caching. Starting 2027-01-12, Gemini 4 models bill automatic cache writes
at 1.25x base input tokens (with a 5-minute TTL and 0.05x reads): for Gemini 4 and newer models,
`GeminiAdapter` therefore opts unique/single-turn requests without a shared `prompt_prefix`
(`profile`, `location`, `search_words`, structuring, and one-shot web research) out of new cache
writes (`cache_control: {"mode": "off"}` on the Interactions API and `cacheControl: {"mode": "OFF"}`
on `generateContent`, with automatic 400 fallback), while leaving automatic caching enabled on
repeated-prefix bulk steps (`scoring`, `quick_pass`, `screen_titles`). Scoring trims standalone legal/EEO/GDPR/no-agency boilerplate
lines (`text.trim_ad_boilerplate`) before building the prompt while protecting all requirement,
language, clearance, visa, duty, compensation and location lines and grounding quotes against the
full original ad text. Research additionally
retains provider source annotations and validates required evidence. Generated URLs are not
provider citations. Missing passage mappings do not become invented quote provenance. A research
answer without any usable source (`AIUnsourcedAnswer`: the provider's searches brought back no
pages) is asked once more, both attempts billed; a second one leaves that check unchecked.

`ai/usage.py` retains available token/tool receipts on successful and failed calls. Unknown
usage is not zero; local prices omit some provider fees/discounts and are not invoices.
Ordinary monthly usage excludes explicitly tagged extra-allowance receipts while the combined
view remains available. `ai/budgets.py` reads private explicit allowance records, preserving
opening spend, currency/multiplier, historical uncertainty and a receipt cutoff. New charges
increase the same allowance across restarts, month changes and search deletion. Exact prepared
inputs select an automatic allowance; explicit client scope supports authorized isolated work.

One ad must never fail a search. A batch over job ads that is refused, cut off or malformed
(`ai.base.ONE_ANSWER_PROBLEMS`) is asked again in smaller parts: scoring job by job, the quick
check in halves. A job that fails alone stays in the search, unscored or unchecked, never
dropped; online look-ups, title screening, travel estimates and re-checks lose only that answer.

Retry behavior distinguishes transport/rate-limit failures from authentication, account and
spending refusals. Retry-After and bounded waits apply. Ambiguous generation failures do not
trigger automatic paid repetition. Stop cancels queued work/waits; an already dispatched
synchronous request can finish first. Completed answers and receipts are retained.

Optional Google background recovery creates one provider operation and retrieves that same ID.
`ai/request_recovery.py` journals attribution locally. A request still being polled refreshes its
heartbeat; another Jobcu process (a tool, a second window, a restart) cleans up only requests that
are finished or nobody polled for 10 minutes, never a running search's. Cancellation/deletion is attempted on
Stop/completion, with startup cleanup for outstanding operations. Unknown cancellation blocks
new generation. Cumulative receipts update the original usage row instead of double charging.
This option uses temporary provider storage and requires explicit consent; default requests
remain stateless. Failed deletion can leave normal provider retention in effect.

## Reuse and capture

Profiles are cached against document/prompt/model identity. `preparation.py` reuses successful
location readings and search-word groups for up to 30 days only when exact inputs, prompts,
schemas, provider/model/host and reasoning settings match. A city's verified comparison over
reviewed reference pages (`reference_sources.py`) is reused the same way while that city's own
evidence reads exactly the same. Any verified, sourced city fact (`reference_places.py`) is
also kept by the person's request (or, after an edit, the fact itself) and the city, whichever
AI and wording established it: used for 90 days without another look-up, and after that still
used for up to a year when a new check can't establish the city. A reviewed place-evidence set
can decide a fact for all cities of a country (`country_decisions`). Unknown verdicts are never
kept; completed research that left a city unknown is not bought again by ordinary searches for
30 days through the same AI route, while an explicit retry or edit looks again at once. The AI's
travel estimates are remembered for 90 days per place, destination and way of travelling.
Google's travel times are kept only when the person chooses (`maps_memory_days`; the owner: 90)
for exactly the same origin and destination points; Settings says that Google's Routes terms
allow keeping only coordinates. Free monthly allowances (Adzuna, JSearch, free web searches, the
Maps route limit) are divided equally over the planned search days still to come
(`budget.share`; a 48-hour search counts as two days, a 72-hour search as three). Paid limits (monthly AI cost and
tokens, web searches past the free ones, Maps past its limit) stop by default or only tell
(`paid_limits`, the owner's choice). A search's share of the free web searches holds either way
(`search.free_web_search_share`; 3% of the allowance is kept back for the employer step and for
searches Jobcu doesn't see): past it the search looks nothing more up, best jobs first, and
neither pays nor asks. With limits that stop, a web look-up that fails after its
searches without a full bill pauses automatic research for the rest of the search, because the
missing bill could pass the limit. With limits that only tell, it is an ordinary outage
(bounded retries), its searches count against the allowance, and the incomplete bill is noted.
Searches seen inside a request that ended without a usage report (the provider failed it, or a
stopped search cancelled it) stay in the usage record but count against neither the free month
nor the search's share where the provider doesn't bill such requests
(`usage.UNFINISHED_REQUESTS_FREE`: Google, whose billing report by SKU matched the finished
requests alone on three search days: tokens exactly, search queries within 5%). There no bill
is missing either, so such a failure is an ordinary outage with limits that stop too. Cost
estimates (the month, a search, the spending limit, the preview before a search) price only
the billed searches (`ModelUsage.unbilled_searches`), and "Search details" names each step's,
with what each step cost by the prices in Settings and the search's total (`search._save_usage`).
A job look-up request that still fails after its retries while other look-ups of the same round
come back is asked again in halves, down to single jobs, so one ad the provider can't handle
doesn't leave its batch unchecked; with no answer yet in the round the service counts as down
and the queued look-ups stop (`jobplace.find_online`).
Plans, other
web research, journeys and new-search scores are not reused as setup. Full-ad caching has its
own bounded age and parser versions. Changed inputs invalidate the relevant cache.

`review_capture.py` provides explicit one-search private capture, off by default. It records
inputs, candidates, decisions, ad evidence, AI attempts, responses and usage outside Git,
excluding keys, HTTP headers and hidden reasoning. Capture starts no search, paid replay or
scheduled monitoring. A capture-required allowance checks both the arm and successful claim
before requests. A capture error remains explicit; missing evidence cannot be reconstructed
from an older run.

A capture also keeps every answer the search's polite client ended with
(`source_answers.py`): the page or data after its waits and retries, a site's human check, or a
network failure, each found again by a hash of what the request asked, so keys in addresses or
headers are never written down. A twin search (`tools/twin_search.py`) runs the same search again
with a second AI setup in a copy of the data folder made right before it: the same form and
start, so the same window of new ads, and the same memory. A request the first search sent gets
that search's answer from the capture, in the order the answers came, without asking the site
again; anything else (another setup's search words, other ads read in full) is asked as usual,
at the site's pace and within the sources the person accepted. No AI answer passes between the
two setups, and two setups' results differ only by what each AI made of the same ads. What
depends on the moment follows the first search: Workday's "Posted 3 Days Ago" counts from the
day in the answer's own Date header, journeys are timed from the search's start, and lists
without dates (`listmemory.py`) are remembered as read at the search's start, so a job new on
one is dated alike however much later the twin reads it.

## Source reliability

Adapters use `sources/http.py` for robots rules, polite request timing, bounded retries and
Retry-After. Each source reports status independently. A career site whose robots.txt asks for a
`Crawl-delay` is read at that pace or slower (up to a minute between requests:
`PoliteClient.keep_pace`). The polite pace is kept per site, except
on servers shared by many companies' sites (Workday's wd1, wd3, wd5...: `http.server_of`), where
all of a server's sites take turns at one pace; such a server that refuses three of its sites in a
row, with nothing answered in between, stops being asked, while one site refusing alone doesn't stop
the others. Ten and thirty minutes after its first refusal, later in the same search, a refused
server or site is asked again, one request each time (`http.ASK_AGAIN_AFTER`,
`PoliteClient.ask_again`): when it answers, its companies are read, the ones it never got to as
well; if it refuses its last chance too, it isn't asked again in that search. The search's notes say how many companies asked for a human check. `sources/budget.py` counts source usage;
collection/detail budgets and hosted AI tool allowances are distinct.

A directory employer's list that answers "not found" is remembered (`gone_lists`); gone in
searches at least a week apart with no answer in between, it has moved or closed and rests: it
isn't asked for a month after it was last found gone, then once more, and it is read as before the
moment it answers. The source's notes name the resting lists. Its new list, wherever it moved, is
found through job sites' links and the person's AI's employer look-up (`employers.py`), so Jobcu
keeps up with moves without the directory being updated; a list the person's AI found is
forgotten at once, as before.

Blocked access remains blocked. Sources whose site terms forbid automated reading (the
Bundesagentur portal, Siemens' Avature site, SmartRecruiters' career pages, ABB's Phenom site,
Gradcracker)
run only for a person who switches them on in Settings, accepting those terms
(`sources.TERMS_NOTES`); they are off by default.
Employer feeds and original pages can change; their directory and permitted interfaces are
recorded in [SOURCES](SOURCES.md). Offline source tests validate parsing and failure handling,
not current availability or complete market coverage.

## Project layout

The root keeps launchers, README, CONTRIBUTING, AGENTS (rules and conventions for AI coding agents;
CLAUDE.md imports it), LICENSE and Python/tool configuration.
`src/`, `tests/` and `tools/` keep their established paths; no extra build step is required.

| Area | Modules and purpose |
|---|---|
| Startup/server | `launcher.py`, `__main__.py`, `app.py`; local server/browser and request safety. `build.py` fingerprints code to replace an older running version. |
| Local persistence | `paths.py` locates private data; `keystore.py` stores masked keys; `settings.py`/`settings_api.py` handle settings; `chatgpt_api.py` signs in with ChatGPT for plan usage and receives OpenAI's return; `claude_api.py` checks the person's own Claude Code for the Claude plan; `gemini_plan_api.py` checks the person's own Antigravity CLI for the Gemini plan; `db.py` owns SQLite migrations; `logs.py` masks keys in private logs; `reset.py` owns deliberate deletion and competing-write protection; `helpcopy.py` makes the copy for help a person can send in one click (database with every score's evidence, settings, documents, log, their optional note and `about.txt`; never keys or sign-ins). |
| Documents/profile | `documents.py`, `documents_api.py`, `profile.py`; uploads, text and cached structured profiles. |
| Search preparation | `preparation.py`; bounded private reuse of exact-input location readings, search-word groups and verified reference-city facts, excluding other research, scores and journeys. |
| Search coordination | `search.py`, `search_api.py`, `overlap.py`, `pipeline.py`, `pool.py`, `selfaudit.py`; progress, collection, decisions, cards, condition reapplication and local post-search anomaly checks. |
| Places/criteria | `countries.py`, `location.py`, `reference_places.py`, `reference_sources.py`, `reference_tables.py`, `places.py`, `placenames.py`, `travel.py`; supported geography, query interpretation, finite reference-city evidence, exact table calculations and measurements. |
| Discovery | `keywords.py`, `wordyield.py`, `employers.py`; multilingual words, what each brought in each search (`search_word_yield`) and words replaced when they found nothing in three searches (`search_words_learned`), employers the person's AI finds every few weeks (a country's short answer, under `employers.SHORT_ANSWER` names, is asked once more for employers not yet named; also those whose careers page lists jobs as plain links: `listpages.recognise` finds the links' shape, kept when a job page carries job data), and employers' career sites learned from the links of each search's jobs. |
| Evidence/matching | `text.py`, `jobposting.py`, `jobpage.py` (job pages without job data, read as text), `dedupe.py`, `filters.py`, `freshness.py`, `listmemory.py`, `relevance.py`, `jobplace.py`, `workplace_memory.py`, `requirements.py`, `recheck.py`, `scoring.py`; text extraction, filtering, dates (also from a job's first sight on its employer's list), research, grounded requirements, saved-ad recovery and fit. |
| Results/evaluation | `applications.py`, `applylink.py`, `employerpostings.py`, `livepostings.py`, `onlinepostings.py`, `vacancy_evidence.py`, `jobidentity.py`, `jobstore.py`, `assessments.py`, `quality.py`, `quality_api.py`; application routes, apply links found on a click, employers' own postings of board-only jobs, polite direct-employer posting verification, verified original facts, remembered jobs, saved results and independent score checks. |
| Private comparison capture | `review_capture.py`; explicitly armed one-run document/candidate/request/response evidence outside Git, without searches, timers or paid replay. `source_answers.py` keeps the job sites' answers for a twin search and gives them to it. |
| `ai/` | `client.py` is the sole AI entry point; provider adapters, schemas, errors and token/web usage. `chatgpt_account.py` keeps the ChatGPT sign-in and `chatgpt_adapter.py` uses the person's ChatGPT plan; `claude_code.py` finds, checks and runs the person's own Claude Code and `claude_plan_adapter.py` uses their Claude plan through it; `antigravity_cli.py` finds, checks and runs the person's own Antigravity CLI (`agy`) and `gemini_plan_adapter.py` uses their Gemini plan through it. |
| `sources/` | Isolated adapters and the registry. `base.py` defines `JobSource`; `http.py` applies polite requests/robots; `budget.py` tracks limits; `matching.py` matches lists; `careers.py` uses the directory; `careerlinks.py` recognizes career hosts. See [SOURCES](SOURCES.md). |
| `data/` | Public reference assets: `employers.json`, `places.csv.gz`, `villages.csv.gz`, `regions.csv.gz`, `postcodes.csv.gz`, `stations.csv`. User data never belongs here. |
| `web/` | `index.html`, `app.js`, `style.css`, `favicon.svg`; plain UI, system fonts, no external scripts. |
| `tests/` | Scripted providers and mocked HTTP; `conftest.py` gives disposable fictional data. `test_imports.py` checks import order; `test_docs.py` checks documentation links and the module/tool map. |
| `docs/` | ENGINEERING, SOURCES and ROADMAP; `guides/` for users. |
| `.githooks/`, `.github/` | Commit privacy guard, issue/PR templates, Mac/Windows/privacy CI. |

## Tools

Run these from the repository root with `uv run python tools/<name>.py`.
Private-data boundaries are described in [CONTRIBUTING](../CONTRIBUTING.md#private-data).

| Tool | Purpose |
|---|---|
| `tools/check_no_secrets.py` | Privacy guard for commits and CI; `--all` scans tracked files. |
| `tools/benchmark_local_matching.py` | Fictional local identity/deduplication comparison against a Git baseline; no saved user data, network or provider calls. |
| `tools/review_search.py` | Read-only, allowlisted aggregate review of saved results; no network/AI. |
| `tools/score_check.py` | Compare scores with independent labels; focused authorized re-scoring and prompt variants. |
| `tools/word_yield.py` | Read-only: what each search word brought in a saved search (jobs, jobs only it found, shown, good, best score), beside its twin search's with `--twin`. |
| `tools/twin_search.py` | A twin search: copies a data folder for a second AI setup right before a search (no AI keys or sign-ins), reruns the captured search there on its job sites' answers and start, and compares the two results. |
| `tools/compare_providers.py` | Replay one private capture's AI requests on another provider/model and compare each step with Jobcu's own rules; `--setup` compares fresh profile, location and search-word readings; `--saved-ads` scores the Score check's or a frozen private ad set against judged ranges and blockers, with each run's reasoning tokens. Paid. |
| `tools/coverage_test.py` | Trace a private independent benchmark through collection/filtering/scoring. |
| `tools/universality_check.py` | Fictional professions through profile, words, relevance and scoring; ESCO vocabulary checks. |
| `tools/made_up_search.py` | A full fictional search in its own data folder. Live/paid runs still need authorization. |
| `tools/demo.py` | A demo Jobcu with made-up data and no requests: one complete search with a scripted AI and made-up job sites in a throwaway folder, then served on it. For trying the pages and the documentation's screenshots (`docs/images/`). |
| `tools/check_employers.py` | Inspect directory entries and candidate career systems; live source checks need current terms. |
| `tools/update_places.py` | Rebuild public GeoNames town/village/region/postcode assets. |
| `tools/update_official_people.py` | Rebuild German towns' official populations (Destatis), which replace GeoNames' figures. |
| `tools/update_stations.py` | Rebuild the main railway stations of major towns across all supported countries from GeoNames. |
