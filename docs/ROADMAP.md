# Jobcu roadmap

Planned work in priority order. Jobcu's priorities are, in order: the quality and coverage of
suitable jobs, then cost, then speed. Every item states why it matters and how to know it is
done. Implementation details belong in pull requests; current behavior is described in
[ENGINEERING](ENGINEERING.md) and source evidence in [SOURCES](SOURCES.md).

## Recently completed (October to December 2026)

- A Gemini plan (Google AI Plus, Pro or Ultra, or a personal Google account's Antigravity quota)
  can stand in for an API key through the person's own, unmodified Antigravity CLI (`agy`), running
  one task at a time: every AI step, web research included, stays on the personal plan, with API
  keys, cloud/ADC env vars and AI credit overages (`useG1Credits`) forced off per run, non-OAuth
  or cloud-billed sign-ins rejected, local/network tools denied, saved threads cleaned up after
  each call, and single-turn JSON prompts with `--json-schema` fallback avoiding the duplicate
  output turn observed when `--json-schema` is passed unconditionally. Settings shows live quota
  meters without AI requests, and searches pause until reset when the limit is reached.
- Searches without location preferences (empty location box, country-only searches, explicit
  "no city preference" / "anywhere" wording, or job-only preferences) never trap jobs under
  "Location not verified yet", display job preferences separately from unchecked location errors
  in Search details, restore legacy saved cards with missing country labels on view, and skip
  unneeded online town look-ups when the full ad is already complete and no place filter exists.
- Employer discovery (`employers.py`) uses search-only web research (`fetch_pages=False`)
  without fetching full HTML pages inside the AI session, since Jobcu's own polite HTTP client
  opens and verifies every candidate careers page directly, cutting plan-route token burn on
  initial country look-ups.
- Ambiguous two-letter codes shared by US states/Canadian provinces and European countries
  (`DE`, `NL`, `MT`, `SK`) are disambiguated by the town or region before the comma so US/Canada
  postings like "Wilmington, DE", "Bozeman, MT", "St. John's, NL", and "Saskatoon, SK" are no
  longer read as European jobs while European towns ("Berlin, DE", "Valletta, MT", "Bratislava, SK")
  continue to match.
- Requirement grounding accepts single/double-quoted skill items copied from profile lists
  (`'SPI', 'I2C'`) and multiple verbatim CV/document passages joined with `;` or `...` while
  still rejecting single prose words, paraphrases, and negated facts.
- Non-location preferences written in the location box ("no senior roles", "no agencies") are
  passed to scoring as intended instead of marking every job "Location not verified yet" and
  skipping online requirement look-ups; saved searches affected by the earlier bug show their
  qualifying cards back in Results on view.
- Concurrent source writers queue through a per-database write lock (`db.connect(..., write=True)`),
  and career-site request budgets without daily or monthly limits skip unnecessary database reads,
  eliminating Windows "database is locked" failures during parallel source collection; a reset also
  re-enables WAL mode for the next search in the same session.
- Jobs new on an employer's list since its last reading count as new however long ago that
  reading was: searches four days apart had sent none of 2,388 such jobs to the title check,
  a channel that gave two of an earlier search's best cards.
- Sitemap URL title extraction (`sitemaps.title_of`) skips opaque IDs (base64 tokens, UUIDs,
  long hex hashes, requisition codes) and generic section words (`jobboerse`, `jobposting`) so
  short readable job slugs reach title screening cleanly and ID-only job URLs open new listings
  for their real titles instead of feeding opaque hashes to AI screening.
- The AI's reading of a person's CV and cover letter includes a few recruiter notes (a skill that
  covers one worded another way, what student or thesis work counts as, what a citizenship
  means for nationality or vetting requirements), and every job's requirements are judged
  with them: the first part of a per-person hiring brief, for anyone's field.
- Employer-posting URL look-ups (`livepostings.py`) use web search without fetching full HTML
  pages (`fetch_pages=False` on Claude plans and Anthropic API), run at everyday effort, order
  verified high-scoring jobs first, and run remaining batches in parallel once the provider is
  confirmed to name real pages, cutting plan token burn and wall-clock time dramatically.
- Public-transport travel times use main railway stations across all 27 rail-served European
  countries Jobcu supports (612 stations across 555 towns in `data/stations.csv`, up from 93
  stations in 3 countries): `tools/update_stations.py` selects main stations automatically from
  GeoNames using multilingual central-station naming, prominence and precision filters alongside
  curated multi-terminus hubs.
- A day given without a time by a country's job service counts as that day in the service's own
  time zone: a 24-hour search started just after midnight no longer shows the job agency's ads
  from the day before yesterday (three such ads had been shown in one search).
- A Claude Pro, Max or Ultra plan can stand in for an API key, through the person's own Claude
  Code (the one route Anthropic allows another program): every AI step, web research included,
  runs on the plan, and nothing can cost money. Jobcu refuses a pay-per-use sign-in, any run that
  would use an API key or fast mode, and Fable models (which can bill usage credits on a plan),
  stops at the plan's limit until it resets, and pauses before the limit when the account's extra
  usage is on. Settings says what is missing until Claude Code is installed and signed in, and
  shows the plan's usage.
- Duplicate detection and source readers handle comma-separated town suffixes ("Engineer, Town")
  and slashless gender markers ("(mwd)"), SuccessFactors pages without a heading strip the
  leading town and state code from fallback URL titles, FreeHire no longer marks 200-character
  truncated teaser snippets as complete ads, and single gone-list notes read grammatically.
- Searches now audit themselves locally at zero AI cost (`selfaudit.py`) and flag silent source
  drops against recent searches of the same countries, sharp jumps or near-total shares of cards
  waiting for location verification, and constant score parts; Eightfold career-site runs also
  note companies whose job sitemaps have not refreshed since before the search window.
- A job whose ad offers several workplaces ("Standorte: Kassel oder Kiel") is checked at each one,
  the job site's town among them, and fits when one of them does: a power-electronics job measured
  only at its job site's town had been ruled out though it fitted from the other.
- A job site's map point outside the town its ad names, with no public transport journey from it,
  is measured from the town's centre instead; only a town with no journey rules a job out (a job
  39 minutes by train from a qualifying city had been ruled out from its point).
- One ad for several towns written two ways on two sites (every town on one, the first and a count
  of the others on the other) is one job, scored once.
- A batch of career titles has room for the model's thinking about each title, so batches aren't
  cut off and asked again.
- A Workday server whose human check lasts half an hour is asked again in the same search, ten and
  thirty minutes after its first refusal, one request each time (89 of 203 companies' lists had
  stayed unread in one search).
- Workday collection caches each site's country-filter IDs locally for 14 days (`workday_facets`,
  migration 33) with automatic self-healing so searches skip the redundant unfiltered page-0 POST
  whenever all searched countries are cached, interleaves employers round-robin across Workday
  shards (`wd1`, `wd3`, `wd5`, ...) with 6 workers while preserving strict per-server politeness,
  skips doomed detail GETs on already-blocked servers before falling back to employer sitemaps or
  FreeHire, and overlaps temporary human-check retries with filtering/details/scoring so searches
  never sit idle waiting for refused hosts while folding late-recovered jobs into the same results.
- Search words learn from what they found: a word that found no job at all in each of the last
  three searches of the same documents and countries is replaced by words the person's AI writes,
  shown the words that found good jobs; a dropped word never comes back for those documents and
  countries, and the new words are judged like the others. On one real Germany search, 13 of one
  AI's 75 words found no ad within 24 hours.
- Each ad now notes the search words that brought it (the words of the job-site requests that
  returned it, or the words a list read whole matches), and every search keeps, per word, the jobs
  it brought, those no other word brought, and the good ones: the first step towards search words
  that learn from their results (`tools/word_yield.py` shows a search's table, beside a twin
  search's). On one real search, one broad word brought 88 jobs and 3 good ones, and 13 words none.
- Scoring trims standalone legal/EEO/GDPR/no-agency boilerplate lines (`text.trim_ad_boilerplate`)
  while protecting every requirement, language, clearance, visa, task, salary and location line
  and grounding quotes against the full original ad; repeated profile/document prefixes across
  scoring, quick-pass and title-screening batches use Anthropic ephemeral prompt caching
  (`prompt_prefix`), and Claude-plan page-fetching research bounds turns cleanly (`<= 28`) with
  snippet-first guidance in `jobplace.py`.
- An employer list found by the person's AI or through a job's link is kept only when its address
  or its jobs name that employer: the AI had once given an HR software maker's own careers page for
  the start-up it named, whose jobs would have shown under the wrong name.
- A country for which the person's AI names few employers (under 30 of the 40 asked for) is asked
  once more for employers not yet named: one AI named about 18 a country where another named 40,
  six of them new lists Jobcu could read.
- Cards of what may be one employer's vacancy offered by several recruiters (one title in one town
  on one day from three or more companies, or from two of which one recruits for a client) name each
  other and say to apply only once; they are never merged. One real search had nine such agency
  cards among its top twelve.
- Web research on OpenAI and the ChatGPT plan lists every page its searches returned, so an
  employer's posting the answer names without citing it can be confirmed: the plan had cited none,
  and none of 36 postings was kept; asked again, 6 of 10 jobs got a confirmed page.
- Two AI setups can be compared on one real search (a twin search): the search's comparison
  capture keeps the job sites' answers, and the second setup reruns the same search from the same
  start and memory on those answers, asking the sites only for what the first search didn't.
- A ChatGPT Plus or Pro plan can stand in for an API key: the person signs in with ChatGPT in
  Settings, and every AI step, web research included, then runs on the plan's included usage,
  never mixed with a paid key. A search that reaches the plan's usage limit keeps what it found
  and continues by itself once the plan allows requests again.
- Search words an earlier reading of the same documents wrote keep finding ads when a newer
  reading words its list differently: the words dropped between three readings found 93 of the
  Bundesagentur's week of jobs that the newest list missed, among them a graduate circuit-design
  role only "Schaltungsentwicklung" finds.
- Personio career sites send titles the search words miss to the person's AI when the job is new
  on the list, like other undated career sites, instead of dropping them (Personio had given no
  job in any search since early November).
- Eightfold career sites (Infineon, STMicroelectronics, Eaton, Qualcomm and others) give their
  recent jobs again: a job whose address the search words miss goes to the person's AI like other
  career sites' titles, instead of being dropped (Eightfold had given no job in any search since
  early November); its page is opened only when the AI keeps it.
- FreeHire's ads are found again: its answers now carry each ad's link as its redirect to the
  employer's page instead of the page's address, and Jobcu had left out every ad without an
  address (194 of a 24-hour search's 207). A count of ads without any link is logged.
- An ad Workday hides behind its human check is also taken from FreeHire's copy read from the
  employer's other career system (Applied Materials' Eightfold site), not only from its copy of
  Workday: 3 of the 20 Workday jobs without an ad in a live search had their whole ad there.
- A job site's map point far from the one town the employer's own career site names no longer
  decides the travel time: a job site placed a Bristol job (the employer's page gave a north
  Bristol postcode) at a village of a similar name 46 km away, and the job was ruled out at 933
  minutes by public transport. A point inside the employer's town is still used as the address.
- When Google refuses its half-price Flex processing, the work that can wait (title checks,
  scoring, requirement checks, reading look-up answers) goes through Google's Batch processing,
  also at half price, instead of at the normal price. Flex was refused at every attempt on a
  whole day while Batch answered the same model in about two minutes; a live search had paid the
  normal price for most of its tokens.
- Cost estimates count the web searches inside the provider's free monthly searches as free:
  Google's bill showed a live search's 351 searches at nothing (its first 5,000 a month are free),
  while Search details had added about $4.90 for them, a third of that search's estimate.
- A job naming several workplaces far apart ("Bristol, Filton or Derby") is checked at each:
  it is a match when one of them meets the conditions about places, and its card names which.
  Before, such jobs were never scored and waited as "location unchecked" (17 related jobs in a
  live search, among them hardware roles at Rolls-Royce, Leonardo and Rheinmetall).
- A requirement the AI found met is no longer turned into "unknown" when its quote of the profile
  is cut inside a bracket or names one item of a bracketed list ("SMPS" in "Switched-mode power
  supplies (SMPS, …)"): 30 of a live search's 31 such refusals were facts the profile states.
- A job whose town nobody gave is scored first and looked up online only when it scores 50 or
  more: before, every such job was looked up before scoring, and a look-up costs several
  scorings (a live search looked up 103 towns before scoring; 47 of those jobs then scored under
  50). A job the ad found online places in another country leaves as abroad, its card saying
  where; before, it waited as "location unchecked" (40 of a live search's 64 waiting cards were
  jobs in the US, Canada, the Netherlands or Australia that job sites listed as UK or German).
- A language level estimated from the same words in the same documents ("basic", "fluent")
  keeps the estimate of the last complete reading, so a new model or a new reading can't move
  every language score between two searches.
- A reading of the person's CV and cover letter is used and kept only when complete: at least one
  language and one wanted role, no entry holding several degrees or the model's own notes, and
  nothing lost against the last complete reading of the same documents. Otherwise it is asked for
  again (three readings at most), then that last complete reading stands in, and the person is
  told. A live search had read none of the person's languages, so every job got full language
  points; a card now also says when no languages could be compared.
- Workday jobs whose ad Workday hides behind its human check get the whole ad from FreeHire's
  copy of the same vacancy (FreeHire reads Workday itself; 7 of 8 found in a live search).
- A search an AI provider's spending cap or used-up credit stopped before its results keeps
  everything it found and continues by itself once the provider accepts requests again
  (checked every ten minutes for a day); Google's spend-cap refusal is named as such, with
  where to raise the cap.
- Search details shows what each step of a search cost by the prices in Settings, and the
  search's total, so the person sees where the money goes.
- When Google's half-price Flex processing was busy at a search's start, the whole search paid
  the normal price; one request now tries Flex again every ten minutes (a refusal costs nothing),
  so a search goes back to half price once Google has room.
- One ad with a control character in its text no longer stops the reading of its whole source
  (Arbeitnow lost all but its first page in a live search).
- The employer look-up no longer opens the careers page of an employer whose list Jobcu reads
  already (one such site answered "too many requests" twelve times in a live search).
- TU Berlin's job exchange (Stellenticket: its research posts and employers' graduate jobs) and
  Dynex Semiconductor (power modules, Lincoln) are read from their sitemaps; new jobs are opened
  and dated by their first sight.
- DLR (the German Aerospace Center, 278 jobs in Germany) and the Leibniz institutes' job list are
  read from their own sites.
- A Workday site whose list names no posting day (MBDA's German site) has its jobs dated by their
  first sight on the list, so only its new jobs count and go to the person's AI.
- Employers whose good matches came only through job sites are read from their own sites:
  thyssenkrupp with TKMS (Atlas Elektronik's electronics development in Bremen), Huawei R&D UK,
  Proxima Fusion, Hypersonica, GKN Aerospace, Sunfire, pro-beam and TOPTICA Eagleyard.
- Jungheinrich (drives and chargers), Ziehl-Abegg (motor electronics) and Hager are read from
  their own lists: a list whose page buttons have no links is read page by page, and a link
  around a whole job card takes the card's heading as the job's title.
- Eighteen more employers read from their own career sites, found through the career systems
  their job links name: ifm, Kärcher, Stiebel Eltron, AGCO (Fendt), CLAAS, Kistler, Miele,
  Pepperl+Fuchs, Bürkert, MBDA's German site, Ford, LAPP, Megger, Cummins, Cambridge
  Consultants, Surrey Satellite Technology, Ceres Power and Enoda.
- Titles and ad texts a site sends escaped ("&amp;", "&#8211;", sometimes escaped twice) read as
  plain text from every source: BAE Systems', Daimler Truck's and Reinhausen's titles showed the
  codes, and one job's copies could differ in title.
- Jobvite career sites are read for a person who accepts Jobvite's terms (Settings): Power
  Integrations' gate-driver jobs in Ense and Munich. The directory check also counts the places a
  list page writes beside its links.
- More field employers read from their own sites: Maschinenfabrik Reinhausen, AEG Power
  Solutions, Bender, Isabellenhütte, Vincotech and Cosworth. A career site's robots.txt crawl
  delay is kept by itself.
- Nine electronics, drives and automation employers that no source covered are read from their
  own sites: YASA, Raspberry Pi, Lenze, FEV, McLaren Automotive, ams OSRAM, Beckhoff, Weidmüller
  and Preh. An Avature ad written under labelled headings is read whole, and the directory check
  learns a sitemap employer's countries also from the towns its job addresses end with.
- UKAEA's jobs are read from its own list (fusion research: power supplies, electrical and
  graduate engineering), with Tokamak Energy, IONATE (grid power converters) and Nidec Control
  Techniques (drives R&D in Wales). A job whose page gives no day or place takes them from its
  list: the list's day or its first sight, and the place written beside its link.
- Pinpoint career sites are read (one request a company; full ads, the job page for the exact
  posting time), and learned from job links: ten UK employers to start with, Rowden Technologies,
  OCU Group's graduate design scheme, Alternative Heat, Plessey, Sagentia, AccelerComm, Aston
  Martin F1, inMusic, LiveLink Aerospace and OxTS. BambooHR isn't read (its terms forbid robots).
- Employers on SmartRecruiters are found by themselves, from job sites' links and the person's
  AI's employer look-up, for a person who accepted SmartRecruiters' terms; for anyone else their
  lists are never read, not even to check them.
- A directory employer's job list that is gone (moved or closed) in searches a week apart rests
  instead of costing a request and a note in every search; it is asked again monthly and read as
  before once it answers, while Jobcu finds the employer's new list by itself.
- BMW's, Porsche's and Daimler Truck's jobs are read from their own sites, whose addresses name
  no title (and BMW's and Porsche's pages carry no job data): the jobs new on their lists are
  opened and read as a person reads a page (title, place, company, the ad), dated by their first
  sight. No saved search had ever shown a job of BMW, Porsche or Mercedes-Benz.
- Mercedes-Benz's jobs are read from its job sitemap (967 jobs, each once in the searched
  country's language). A sitemap whose job addresses don't say "job" is read by the pattern the
  directory gives; pages new on a list are opened first, and the directory check samples the
  whole list when its dates can't order it.
- Five more Workday sites are read: BD's in Germany and Ireland, Frazer-Nash (UK), NCR Atleos
  (hardware engineering in Dundee) and Videojet (Germany, UK). They had answered with Workday's
  human check during a directory check and answered normally when asked again, one at a time.
- Jobcu recognises by itself an employer's own list of plain job links when the person's AI names
  that employer: the shape of the links (a job number in the same place) and one job page with
  job data are enough; such lists are read from the next search on, on any system.
- 55 more employers in electronics hardware are read directly, found through FreeHire's
  catalogue of employers' own job systems: Neura Robotics, Quantum-Systems, Rocket Factory
  Augsburg, Heraeus, STIHL, Enercon, AVL, Knorr-Bremse, SiTime, the Plath group, VACUUMSCHMELZE
  in Germany; AMETEK, Pickering, Spellman, Cambridge GaN Devices, Filtronic, Oxford Quantum
  Circuits, Integral Powertrain, Open Cosmos, Babcock's and Graphcore's graduate jobs and others in
  the UK.
- Employers' own job list pages can be read, whatever application system runs behind them:
  dSPACE, Würth Elektronik (rexx), Pfisterer (MHM) and Diehl (umantis) to start with, and in
  Ireland Tyndall National Institute (JazzHR) and MBRYONICS (Rippling). Where a job's page has
  no job data, the job comes with the title, place and day its list gives it. The German
  application systems without a reader (coveto, JOIN, rexx, umantis, HR4you, onlyfy) were
  counted first: in electronics their ads are few and mostly agencies' and building firms', and
  they reach Jobcu through FreeHire already, so they got no readers of their own.
- Rheinmetall's jobs are read from its own site's sitemap (1,423 jobs). A sitemap listing each
  job in many languages counts it once, in the searched country's language; titles the search
  words miss reach the person's AI when the job is new on the list, as on SuccessFactors.

- A job leaves the list only when its removal is certain: a route that accepts only UK residents
  (CV-Library) or a link the person marks unusable. A page that is gone or refuses the person's
  country is explained on click with a web search, and the job stays. For good jobs whose links
  can't take the application, the person's AI looks up the employer's own posting, kept only when
  its web sources list it; cards found for one posting are marked as possible duplicates.
- Clicks skip middleman pages: Jobcu reads the clicked page then and sends the browser to its one
  clear apply link (never during a search, as such links may be paid per click). Good jobs that
  only had job-site links get the employer's own posting looked up online, and employer pages open
  directly.
- The job memory recognises a job by the town its location names, and marks cards a site listed
  late, so jobs seen before aren't presented as new. A job an earlier search showed with its
  score stays hidden whatever its date (one listed only while its place was being checked comes
  back to be judged); one shown a week or more before and really posted again is assessed again
  and listed with a "Reposted" label.
- The result lists of the last 90 searches are kept; older ones are deleted only when a new
  search starts, never while the person may still apply from the latest list.
- One card for an ad found twice: duplicates are looked for again once the full ads are read
  (an agency's ad that one site lists without its text), a shorter and a longer employer name
  count as one when place, title and text agree, and one ad listed for several towns names the
  other towns on each card. A job joined this way is matched to the job memory again, so an ad
  an earlier search showed doesn't return as new.
- A job site's short summary or cut-off text is treated as part of the ad, not the whole ad,
  without buying JSearch details that would repeat it: one search had five jobs at 70 or more
  judged from such fragments as if every requirement had been seen.
- A company written without its spaces (FreeHire names some by their career site's address,
  "riedelcommunications") is the same company: one saved search had two such jobs as extra cards.
- Town sizes in Germany come from official statistics (Destatis, 2,059 towns) instead of
  GeoNames' mixed-age figures: Braunschweig had wrongly fallen below "0.3% of the country's
  people", so its jobs were measured against Hannover, 79 minutes away.
- Workday's wd1 and wd5 servers (85 employers, Analog Devices and Medtronic among them) are read
  again: a robots.txt behind a human check sets no rules, as the robots standard says, while a check
  on the ads is never passed, so those jobs come with title, place, date and the employer's link.
  Where the employer's own career site lists the same vacancy number (GE Vernova, Johnson &
  Johnson, Thermo Fisher, Danaher, RTX), the full ad is read there instead.
- An employer that starts hiring in a new country is read there at once: on career systems whose
  one answer lists every job (Workday, Greenhouse, Lever, Ashby and others), every directory
  employer is asked in every search, not only those known to hire in the countries searched.
- Gradcracker, the UK's board for engineering and technology graduate jobs, can be read: only the
  graduate lists of the areas the person's search words name (electronic and electrical, hardware,
  ...), whole, with a job counted as posted on the day it first appears there (the board gives no
  dates). Its legal page forbids scraping, so it is off until the person switches it on.
- Jobcu learns employers' own career sites from the jobs it finds: when a job site's copy of a
  job links the employer's Workday, Oracle, Greenhouse or SuccessFactors list and Jobcu doesn't
  read it yet, the list is checked during the search and read from the next search on. Lists that
  move (as NXP's and Dell's did) and new employers are picked up without a directory update, with
  no AI and no web searches; search 21's job links named 13 such sites (Honeywell's newer Oracle
  site, Oxford Nanopore, Ralliant among them).
- Workday is read at one polite pace per Workday server rather than per company: its servers ask
  one computer for a human check once it has sent them a lot, and then refuse every company for a
  while. A server that refuses three companies in a row isn't asked again in that search (one
  company refusing alone doesn't stop the others), and the search's notes say how many asked.
- Siemens' and Siemens Energy's own career sites (Avature) can be read, country by country: Siemens
  had 381 jobs in Germany, 155 in the UK and 15 in Ireland; few of them reached Jobcu through job sites.
  Siemens' terms forbid automated reading, so the source is off until the person switches it on.
- Schneider Electric and AMD are read through their Jibe career sites (newest first, full ads, a
  few requests), and Arm and BAE Systems through their own job sitemaps.
- Phenom career sites can be read: ABB, Siemens Healthineers, Thermo Fisher, Danaher, RTX, GE
  Aerospace and Exyte, each country's list with its posting days in a few requests. ABB's terms
  require permission for scraping, so the source is off until the person switches it on.
- SmartRecruiters career pages can be read: Continental, Aumovio, Renesas, ALTEN, Ramboll, AECOM,
  Wabtec, Assystem, Brainlab, XP Power and Averna. Its terms for job seekers forbid automatic
  access, so the source is off until the person switches it on.
- The employer directory was read again in full and keeps every country an employer has hired
  in, so a job it posts in a country with no opening on the day of the check is still read.
  New: ZEISS, Freudenberg, Signify, Avnet (Silica, EBV), 3M, Rolls-Royce Power Systems' early
  careers, Advanced Energy, Bertrandt, Teradyne, Skyworks, Lear, Celestica, Seagate, Keysight,
  Northrop Grumman, Lam Research, Vertical Aerospace, ZeroAvia, Honeywell Aerospace, Socomec,
  Garrett, and Leonardo UK and Arrow on their Phenom sites.
- More employers read directly: Woodward, BorgWarner, Evolito, Altera, Leidos, Emerson, and Micron's
  and HP's own Eightfold sites; NXP at Workday's newer address (its old one stopped answering) and
  Dell on its new Oracle site.
- Stop keeps what is scored: once jobs are scored, stopping a search builds the list from them,
  and "Retry incomplete checks" finishes the rest.
- Only web searches the provider bills count against the free monthly searches and a search's
  share: searches inside requests the provider failed, or a stopped search cancelled, are kept
  in the usage record but not counted where the provider doesn't bill them (measured against
  Google's billing report). Such a failed look-up is tried again like any outage, also when
  paid limits stop work: it no longer pauses the rest of the search's online checks. Cost
  estimates price only the billed searches, and "Search details" names each step's.
- SuccessFactors career sites with their own job layout are read in full: the ad and its real
  title where the page marks them in a block without a type (five large employers' jobs came
  in with a page address for a title and no text), one title where a page marks it twice, and
  no job where a listed page only says the position is filled.
- Career sites that give no posting date (13 of the 49 SuccessFactors sites) are dated by their
  own list: a job that appears between two readings a day apart is posted that day and joins
  the main list, and one listed since before the window can show a job site's fresh copy to
  be a repost. Before, every job of theirs stayed under "Posting date unknown".
- One card for a job a career site lists once per language: the listings are joined by the
  site's own vacancy number, or by their shared untranslated ad, and the version the person
  reads best is the one scored. Before, the same job showed twice, sometimes 12 points apart.
- Jobs close to the person's own work no longer all show 80: inside the "same kind of work,
  with gaps" band the most a job can score rises with every role point (83 to 93 from 31
  points), and a job with an unconfirmed central requirement can reach 86. Measured on the
  judged ads without AI calls (clear pairs ordered better, 7.7 instead of 5.9 of the ten best
  ads in the top ten, as many scores within their judged range); no score falls. A UK card
  without the sponsorship deduction now says that the ad offers sponsorship.
- A job whose only link can't take the person's application also offers the company's own
  website, when a job site names it, beside the web search.
- A SuccessFactors job posted for several towns is placed in its main town (the one its address
  names), not the first one its page lists: one such job was placed in Spain and left out.
- SuccessFactors titles the search words miss reach the person's AI like other career sites'
  titles: only jobs new on the list since the last reading, in a country searched; a page is
  opened only for a title the AI keeps.
- Jobs that aren't the person's kind of work are ordered like a careful reader would: inside
  the "related job" band the most a job can score rises with its role points (51 to 60), and
  below 28 role points its other gaps (far more experience asked, a language the person lacks)
  count too instead of all showing 60. Measured on the judged ads without AI calls: clear pairs
  ordered better, about 11 more of 62 scores within their judged range, the top ten unchanged;
  no job crosses 70 in a saved list.
- A job the person has never seen, which the employer's own career site lists from before the
  window while a job site dated it again inside it, is listed as reposted, with the day the
  employer first posted it and the employer's page as its link. Before, such jobs were hidden
  where Jobcu read the employer's older entries and shown as new where it didn't.
- A job only job sites listed, of an employer whose Workday, Oracle or SuccessFactors career site Jobcu reads,
  gets the employer's own posting from that site's search: the employer's link, full ad and
  date (an older posting makes it a labelled repost). The posting joins only when the duplicate rules
  take it for the same job.
- Six more employers' own career sites are read (Agile Robots, Riedel Communications, Mynaric,
  planqc, STABL Energy, Delta Energy Systems), found where saved results had good matches only
  through job sites.
- Scoring: a language wished for in the ad's own language counts like a required one; lead, head,
  principal and staff titles are capped for early-career profiles; the sponsorship penalty
  applies to UK jobs only. Roles are graded by closeness to the person's own specialist field,
  and explicit junior, graduate and training-programme roles in their discipline count as the
  same kind of work for early-career people.
- The Federal Employment Agency (Bundesagentur) as an opt-in source under its terms.
- FreeHire, a free source without a key: employers' own ads from about 220 career systems
  (many that Jobcu's employer list doesn't name), with the full text and the employer's link.
  Dated by the earlier of the ad's date and FreeHire's first sight, so re-dated ads stay old.
- Google Flex: the same Gemini model at half the token price, used together with request
  recovery, with retries and a normal-price fallback.
- A fair monthly share of the research provider's free web searches, asking before more.
- Fewer web searches per online job look-up, with the same ads found.
- Reviewed official tables: a city's unlabelled total row counts when it is unambiguous.
- Verified reference-city facts kept for 90 days whichever AI found them (and kept beyond that
  when a new check can't establish the city); a reviewed decision can settle a whole country;
  unknown cities are not bought again for 30 days unless the person retries.
- Free allowances divided equally over the planned searches (a 72-hour search takes three
  parts); paid limits can only tell instead of stopping; Google's travel times can be kept
  for the same place (the person's choice), AI estimates for 90 days.
- Claude, OpenAI and OpenRouter requests stream, so a silent long request is not cut by a
  network idle limit.
- An ad found online in two versions keeps the stricter requirement and says so.
- A larger private evaluation set (about 200 judged ads with blockers) whose decision metrics,
  pair ordering, top 10, bands, blockers and each model's reasoning share, come straight from
  `tools/compare_providers.py`.
- A one-step recommended AI setup in Settings, in plain language.
- A cost preview before each search, from the recent searches' measured usage.
- Provider-neutral scoring: work rights are read once per country and compared with an ad's
  clause in code, every OpenRouter model is checked to really reason, and cheaper models
  were compared again on equal terms (none matched Gemini's ordering).

## Next: measure, then protect quality

1. **Real-search measurement.** Record per-step web searches, tokens, served tier and wall
   time for the next searches and compare them with the provider's bill. Done when the
   expected savings are confirmed or any regression is fixed.
2. **Gemini reference on its own connection.** Compare the evaluation set on Jobcu's native
   Gemini connection (OpenRouter's route reasoned less often), as the reference for the items
   below and for any later model comparison.
3. **Seniority calibration.** Lead, head and principal roles are scored too high for early
   career profiles; plain senior roles stay realistic. A first wording change lowered some
   lead roles but stayed within run-to-run noise; retest with two runs on each side and ship it
   only if ordering improves without losing blockers or top results.
4. **Related roles with different daily work.** Service, field, test-rig and pure project
   management roles can land in the "maybe" band for people who want design work. Test whether
   the rubric's examples or the preferences part should place them lower, under the same rule.
5. **Stream Other API requests** where a service's streams are shown to report usage, as
   OpenAI and OpenRouter requests now do.

## Then: coverage

6. **Original postings for more jobs.** A direct employer page is now checked against the
   vacancy before using its title, date or workplace. Dates from grouped research stay with
   their own vacancy. Extend the online look-up of the employer's own posting
   to other good jobs whose only links are sites that refuse Jobcu, prefer employer pages over
   other job sites, and use the original posting date. Measure per AI provider how often the
   right open page is found: the log counts each look-up's postings kept and why the others
   weren't. Measured on Gemini: its sources are redirect links that name no page, so no posting
   could be confirmed and each look-up used about 30 web searches; Jobcu now skips these look-ups
   for a provider whose sources name no pages and tries again after two weeks. Started for such
   providers: a job only job sites listed, of an employer Jobcu reads on Workday, Oracle or SuccessFactors, gets
   the employer's own posting from the employer's list search. Next: Eightfold lists (also read
   newest first). Measured on the ChatGPT plan: its answers name pages without citing them; since
   its searches list the pages they returned, 6 of 10 good jobs got a confirmed page.
7. **Search words that learn from their results.** Each search now keeps what every word brought.
   Next: after a few searches of the same documents, a word that found no good job is replaced by
   the person's AI with that evidence, and a word that alone finds good jobs is never dropped; done
   when such replacements find jobs with no drop in the best cards, for any person and provider.
8. **Free source allowances.** Make sure monthly free allowances, such as JSearch credits, are
   fully used across searches without paid overruns.
9. **Coverage benchmark.** Compare Jobcu with an independently collected sample of real
   vacancies and fix the largest missing sources or over-strict filters.

## Later: simplicity

10. **Module size:** split `search.py` and `location.py` only along existing stage boundaries
   when a change touches them.
