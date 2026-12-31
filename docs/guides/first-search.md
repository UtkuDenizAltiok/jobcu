# How to use Jobcu

Jobcu looks for job advertisements and explains how well they appear to fit your background.
You choose which jobs to read and apply for. Jobcu does not send applications for you.

**In short:** set up your AI once, add your CV and cover letter, write where you want to work,
choose how recent the ads should be and which job types you want, and click **Find matching
jobs**. Then read the matches, best first: each one shows its score, the reasons, and links to
apply. Earlier jobs still in your posting window stay visible. The sections below
explain each step.

This guide starts after you have [opened Jobcu](install-and-start.md#start-jobcu).
Do everything below on the Jobcu page in your browser. Keep the separate text window open
while you use it. Enter your keys and documents in Jobcu, never in chat or a public report.

## 1. Set up your AI service

On your first visit, the **Search** page shows **Make Jobcu yours**. Its checklist tells you
what is still missing: your AI setup, CV or cover letter.

Click **Set up AI** to open Settings. Follow [Set up your keys](getting-your-keys.md#connect-your-ai-service)
to choose your AI service, save its key, choose a model and test the connection. Then click
**Search** at the top of the page to return. You usually only need to set this up once.

The AI reads the necessary text from your documents and search to help find and score jobs.
Your provider may charge for this work. Check [usage and limits](getting-your-keys.md#control-usage-and-cost)
before your first search.

## 2. Add your CV and cover letter

Jobcu needs both documents. Your **CV** describes your experience, skills and qualifications.
Your **cover letter** helps explain the work you want and what matters to you. For this search,
it can describe your general interests; it does not have to address one particular employer.

1. On the **Search** page, click **Add CV** in the checklist, or **Choose file…** beside CV.
2. In the file window, find your CV, select it and confirm your choice.
3. Wait for its file name to appear beside **CV**. This means Jobcu has added it.
4. Click **Add Cover letter**, or **Choose file…** beside Cover letter, and repeat the process.

| Document | Files Jobcu can read |
|---|---|
| CV | PDF (`.pdf`) or Word (`.docx`) |
| Cover letter | PDF (`.pdf`), Word (`.docx`) or plain text (`.txt`) |

Each file must be no larger than 10 MB and contain readable text. A photograph or scanned
picture may not work. If Jobcu cannot read the file, use a PDF or Word file exported from
your document editor. Help: [Document problems](troubleshooting.md#my-document-will-not-upload).

Once a document is added, **Replace** lets you upload a newer version. **Remove** removes it
from Jobcu; it does not delete the original file on your computer.

**What Jobcu understood** shows the background and sought roles used in your last search.
A thesis or student placement under **Current or most recent role in your history** describes
past work; **Roles you're looking for** describes the jobs being sought. Unchanged documents
normally reuse their saved understanding. To read them afresh, click **Reset document
understanding** in that window. Your next search reads them again using your AI allowance;
resetting itself uses no AI and keeps your documents and earlier results.

**Anything your documents don't say** is optional. Use it for a language level, citizenship
or security-clearance detail relevant to a job requirement, if your documents leave it out.
You can leave this box empty. It is not a general place to add more skills or search locations.

When all three checklist items are ready, **Find matching jobs** becomes available. You do
not need Adzuna, Reed or Google Maps keys to get started.

Below the button, Jobcu shows what a search like your recent ones used with the same AI:
about how many tokens and what they cost from your price table, how many web searches, and
how many of your free web searches are left this month. It is based on your last finished
searches with that AI, so it appears after your first one.

## 3. Tell Jobcu what to search for

<img src="../images/search-form.png" alt="The search form: the two documents, the place, the posting window and the job types" width="600">

In **Where do you want to work?**, write the places and conditions you want in ordinary words.
For example:

- *Dublin or Cork.*
- *Germany, Ireland or the UK.*
- *Germany, within 50 minutes of a city centre by public transport.*

### More detailed requests

You can also describe the kind of place you want to live or work in. These examples show
how to ask for population limits, local services and facts that need online research:

| Example request | What you are asking Jobcu to check |
|---|---|
| *Exclude cities where far-right parties received a higher share of votes than their national share in that country's latest national parliamentary election.* | Compare the parties' percentage of votes in each city with their percentage across the same country, using the same election. Jobcu asks your AI to identify the parties using reliable sources. |
| *Cities with at least three Turkish supermarkets.* | Find cities with that many Turkish supermarkets. Giving a number makes your meaning clearer than just saying "several". |
| *Somewhere with several Turkish supermarkets and shops open on Sunday.* | Check both the local shops and Sunday opening. Say which shops must open on Sunday if you mean the supermarkets specifically. |
| *A university town where more than 20% of the population are students.* | Look for places meeting your student-population condition. |
| *Cities with at least 0.3% of their country's population.* | Work out a different minimum city size for each country, using the population data included with Jobcu. |

You can put several conditions together. For example:

> Germany or Ireland. Jobs in, or within 50 minutes by public transport of, a city with at
> least 100,000 people and several Turkish supermarkets. Exclude job towns and the cities
> I would commute from where far-right parties received a higher share of votes than their
> national share in that country's latest national parliamentary election.

Say whether a condition applies to the job's town, the place you would live, or both, if
that distinction matters to you. The example above asks for the election condition in both.

For **within a journey time of a city**, a population minimum describes the city you could
live in. The workplace may be in a smaller town within that journey time. If you require the
workplace town itself to meet a population minimum, say that explicitly.

Election results, shop counts, opening hours and student numbers need web research through
your chosen AI. Information may be incomplete, and a provider or model may not support
research. Jobcu shows sources when supplied, labels estimates, and marks a condition
**not checked** if it could not check it. A condition marked **not checked** does not filter
jobs. Read **Understood as** and the explanations; use **Edit** to correct them after the search.

### Choose your travel, posting window and job types

Be clear about any distance, travel method or place that matters to you. For travel conditions,
Jobcu tries to find a journey into the reference place unless you ask specifically for its centre.
With Google Maps, a public-transport journey goes to the city's main station nearest the job (its
centre if Jobcu has no station for it). If that is close, Jobcu also tries a calculated city-edge
point and, for a near miss, later trains, and keeps the fastest. These samples can miss faster
connections to other districts.
If an ad gives no address, the journey starts at its town's centre. Check the actual workplace
and route before relying on a time. Travel estimates are labelled. Leaving the box empty
searches all supported countries, which can take longer and use more AI.

Next, choose **Posted within**. This is how recently an advertisement was posted:
**24 hours** means the previous day and suits searching each day to apply early. New setups
start with this choice; Jobcu remembers your saved selection. You can also choose 6 hours,
48 hours (two days), 72 hours (three days), or 1 week. This is the age of ads, not how long a search runs.

Under **Job types**, tick at least one type you would accept. For example, tick **Full-time
permanent** for ongoing full-time work, or **Internship or working student** for those roles.
You can select several types. Tick **Don't include remote jobs** only if you want to exclude
jobs advertised as remote work.
Full-time student placements still count as student jobs. An unknown job type stays eligible
until evidence establishes a type you did not select: the employer's own job system or the ad
itself, not only a job site's label. A job that offers an office as well as remote work is not
treated as remote.

## 4. Start the search and answer any questions

Click **Find matching jobs**. Jobcu shows **Searching…** and the steps it is working through.
Keep the browser page and the text window open. The time needed depends on the places,
sources, AI model and your account's limits; a one-day search usually takes between half an
hour and an hour. Wait until the heading says **Search finished**. That heading means the
results have been saved on this computer.

<img src="../images/search-steps.png" alt="A finished search: each step and what it found" width="520">

Jobcu shows all steps even when some use saved answers. **Using saved document understanding**
means it did not ask the AI to read the unchanged documents again. Successful location readings
and search words are also saved privately for up to 30 days. Their steps say **Using saved
location understanding** or **Using saved search words** when reused. Changes to the relevant
inputs, prompts, model or reasoning settings need a new answer. Even one letter, space or
line-break edit in **Anything your documents don't say** rereads the profile; an edit in
**Where do you want to work?** rereads the location. Either edit prepares new search words,
even if the AI happens to understand the edited text the same way. Changing only the location
does not need to reread your unchanged documents. The first successful setup
after this update creates those saved answers; older result snapshots cannot seed them safely.
Live place facts, jobs and scores are still checked afresh. Failed or incomplete setup answers
are tried again. Clearing search data removes the reusable answers and makes setup repeat.
This avoids repeating setup work; it does not skip sources, hide uncertain requirements or
reduce the checks used to score jobs. Existing results keep their original evidence and warnings.

**Finding employers for your kind of work** searches for employers and checks which career
lists Jobcu can read. Completed country lookups are normally reused for two weeks; their job
lists are read on each search. Failed or incomplete countries are tried again on your next
normal search, with a note explaining what remains. A failed lookup is not proof that no
employers hire for your work. After updating from an older version, Jobcu rechecks the old
discovery timestamps once because they could also represent failures. Existing employers and
results stay saved. This work uses your AI allowance within existing controls; it does not
start a separate job search or require you to reset anything.

**Checking the best jobs online** seeks extra evidence for promising jobs: their workplace
town when missing, and requirements omitted from short summaries. Your AI searches for the
same vacancy, then organizes the findings so Jobcu can recheck fit and location conditions.
It does not independently audit every score or guarantee the job is suitable. Complete ads
already read are preferred. For matched copies of the same job, usable complete employer text
takes priority over a longer board description. An incomplete employer copy still uses a
complete alternative when available; missing evidence remains unchecked. Related jobs are checked in
small batches, and each batch can need a web-research answer and another AI answer to extract
the facts. Provider thinking, search tools, connection retries and throttling can make this
stage slow. Its job counter measures progress, not proven accuracy or an estimate of time left.
If an online check fails, the existing job evidence is kept and missing details stay uncertain.
If the connection fails before a request is sent, Jobcu can wait and retry. If a reply is lost
after the request may have reached your provider, it stops automatic requests on that path:
the provider may already have charged. Completed work is kept. Once the service is available,
use **Try to check it again** for saved evidence. Stop also cancels queued work.
Jobs already known to be outside your selected job types or excluded remote-work choice do
not receive these extra online checks.

Jobcu uses workplace facts already provided by a source before looking them up online. Ashby
employer ads include structured primary and secondary towns/countries as well as free-text
locations. A known town can avoid an extra location check; a region or missing town still needs
evidence. A recently sourced town can be reused for the same unchanged listing for 30 days.
Jobcu checks it against your current travel rules. It saves online town searches for jobs
with a fit of 50 or more before deductions. Lower scores can still use the ad and saved evidence.
Clearing search data also clears remembered workplaces.

The first source count says **ads collected before matching and duplicate removal**. It can
be much larger than the final results: employer lists include other professions, and several
sites may list the same vacancy. Jobcu checks additional titles because fixed search words
can miss relevant work. A large collected count is not a count of suitable jobs or proof of
good coverage. Use the final results and their explanations to decide what fits.

**Posted within** uses the available posting-date evidence. Day-only dates are kept when
that day may overlap the window; unknown dates have their own section. A source's date is
not independent proof of the original employer posting date. Greenhouse edit dates are not
treated as new postings. Its existing detail read can recover the original publication and
application deadline before scoring. JSearch can recover a missing posting date even when
its full text is already available, within your existing source allowance. Known dates do not
trigger extra JSearch requests just because no application deadline is supplied. If none of
the matched ads provides a posting date, the job stays in **Posting date unknown**. Check
originals for uncertain dates rather than assume every collected ad first appeared within
exactly 24 hours.

During the search, Jobcu may pause to ask whether to go beyond a limit you set:

| Button | What happens |
|---|---|
| **Score … more** or **Look up … more** | Continue this search with more AI work. This may use more of your allowance or cost more. |
| **Show results now** | Decline the extra work requested. Jobcu completes its remaining steps and shows results; some jobs may be unscored or have unchecked details. |
| **Always score them all** or **Always look them up** | Continue now and remove that particular search limit for future searches. Monthly limits still apply. |

Choose an **Always** option only if you want that lasting change. You can restore a number
in **Settings → Usage and limits**, then click **Save limits**.

Duplicate removal happens before full ads are read. **Checking workplaces and location
conditions** follows full ads when needed; it can find evidence that changes which jobs are
eligible for scoring. A completed step stays **Completed**. **Stopped before completion**
means work was interrupted; **Not completed** means the search did not reach that step.
Stopping before scoring can leave no result cards. The stopped attempt and completed candidate
evidence are kept locally, including when you reopen Jobcu; previous saved jobs and marks remain.

If a search stopped before it produced cards and its candidates were saved, **Continue saved
search** uses those candidates with the original search choices. Read the confirmation before
continuing: remaining work uses your current AI settings and may cost more. Completed lookups
are reused. No new jobs are collected; missing full ads may still be read. Check service and
billing first after an interrupted AI request. If the saved candidates are unavailable, this
button is not offered.

To cancel a running search, click **Stop**. To try again, wait for it to stop, then click
**Find matching jobs** again. A new search uses AI again and may incur further charges.

If a job site asks Jobcu to pause, the progress notes explain the wait. It can last several
minutes. Jobcu respects that site's delay while other sites continue; it keeps ads already
found. While Jobcu waits for a site, it can show the jobs it has scored so far.
Each new job keeps its own score and links. You can save it once the search finishes.
**Stop** cancels readers waiting for a retry. A request already being sent can finish
before stopping completes. AI retry waits and queued AI requests are cancelled too; work
already sent may finish and incur a charge. Jobcu skips pages that disallow automated
access. If a career site asks for a human check, Jobcu may try the list again later without
answering the check. Keep your search data when fixing a billing or connection problem.

An unrelated rejected AI request does not change your chosen reasoning level for later work.
For built-in providers, Jobcu tries the model's own default once only if the provider explicitly
says the whole reasoning control is unsupported. It remembers that compatibility choice only
after a usable answer. A rejected effort level or another request problem does not trigger
this fallback. Custom API reasoning controls are kept as chosen.

For **Google Maps**, the current step shows the retry wait and one progress note explains it.
Jobcu retries temporary failures within **Settings → Usage and limits → Maps routes per month**.
Every attempted matrix element counts toward that limit, including retries; reading an already
known response does not count again. Known daily/monthly or zero Google quotas are handled
immediately. A Google quota and Jobcu's monthly limit are separate controls.

Public transport checks use the next Wednesday at **10:30 a.m. in the job's country**.
This gives a consistent weekday comparison outside the usual morning rush. Driving times
ignore live traffic. This is a representative journey, not an average measured across the day.
The same time is used for fallback AI estimates. Earlier morning estimates are checked again
when needed; new matching estimates can be reused for 30 days.

Times already measured remain usable, including when another sampled route fails. A failed
or missing route calculation does not prove a job is too far away. Jobcu uses labelled AI
estimates for unresolved towns where available, within your AI limits; otherwise the journey
says **couldn't be checked** and that travel condition does not remove the job. A long sample with an
unchecked alternative also stays uncertain. An explicit **No sampled journey found** is a
different outcome. Read each card's source: a fallback estimate is not a Maps measurement.
Checking the nearest few cities does not rule out other cities within possible reach. Such
jobs stay uncertain until those alternatives are checked. A population-derived city radius
does not prove the workplace is inside that city; a named workplace needs its own journey
unless the ad identifies it as the reference city. Asking for the city centre also requires
the journey from an address elsewhere in that city.
If Google's response does not identify when a quota resets,
Jobcu says so. Check your project's Routes API quotas when needed; raising them can increase
spending. Historical saved results keep their original messages. The assistant manages Jobcu
as development needs, using isolated tests/previews where useful and protecting active searches.

## 5. Check that Jobcu understood you

Jobcu checks hard location conditions before sending a job for paid scoring. A small workplace
can qualify through a suitable city within your travel limit; the workplace itself need not
meet the city's population rule. Your own percentage, named cities or ranking rule controls
which cities count.

Jobs that fail are left out. Jobs awaiting city facts, a workplace or a journey appear under
**Location not verified yet**, below the other results, with the missing evidence shown. When a
strong match (70 or more) is waiting there, a link under the number of jobs found takes you to it. They remain available for a
later check or condition edit and never count as matches before the evidence arrives. Such a
job doesn't count as already shown: if a later search finds it again, it is checked again. When the
workplace itself is known, the job is scored, so you can see which ones are worth checking
yourself; a job without a known workplace is not scored from a guessed place. Research and travel checks can still
use their normal service allowances, so this rule is not a provider spending cap.

Confirmed copies share one card, assessment and set of marks. Jobcu checks the arithmetic
and prefers a complete assessment from the full ad. When equally complete copies differ, it
uses the assessment supported by more copies, then the original listing to break a tie.
An unresolved conflict about requirements or country stays visible without a single score.
Original assessments remain in the local history. A matched
older copy or remembered earlier showing can rule out a repost despite a new board date. A job
Jobcu showed you a week or more ago that is really posted again is checked and scored again with
today's ad and appears with a "Reposted" label, unless you applied or marked it Not interested.
When the employer confirms a later publication and every dated copy is newer than your previous
assessment, Jobcu can check it again immediately.

If the ad and its feed name different workplaces, Jobcu keeps the conflict visible and does
not score or measure a journey from a guessed town. Correct workplace evidence is needed.
When an existing online ad check reveals different main duties, its supported evidence can
raise or lower the role-and-skills score. A shared title or tool is not enough to confirm
central specialist expertise; uncertainty in a required central skill limits the match band.

Above the results, **Understood as** shows how Jobcu interpreted your location conditions.
Read it before relying on the matches.

If a condition is wrong, click **Edit** beside **Understood as**, correct it, and click
**Apply to the jobs found**. Jobcu checks the jobs it already collected against your change.
This can use AI again. To look in a different country or collect a new set of jobs, change
**Where do you want to work?** and start a new search instead.
Wait for **Your changes are applied** before closing Jobcu; the corrected results are then saved.

If checks failed or remain uncertain, click **Retry incomplete checks** above the results.
The window counts missing reference-city facts, saved full ads with uncertain requirements,
and incomplete ad/workplace checks before you choose **Retry checks**. This uses AI within your
existing limits and does not collect another set of jobs. Jobcu keeps recently verified city
facts, retries the gaps and compares uncertain requirements against the saved full ad and profile. Job checks
wait until hard location conditions pass. An earlier attempt that found no usable ad is
retryable; completed checks are reused. Confirmed requirement failures and saved assessments
survive; supported new evidence can revise the affected score parts. Stop keeps completed
comparisons for the next attempt; displayed cards are rebuilt when recovery finishes.
If a retry cannot verify its supporting wording, Jobcu keeps the earlier verified requirement
and its score limit, and explains why the latest retry was inconclusive. Supported later evidence
can resolve it; a failed answer cannot improve the match by erasing the requirement.

**Excluded jobs and links** also lists jobs whose exact original confirms closure or an older
publication. Each entry gives its evidence and source. **Undo evidence exclusion** removes that
fact without deleting saved history, changing your marks or running a search; other search
rules still apply. A website error or a refreshed board date alone cannot establish closure
or a fresh original posting.

If city research completed but converting its answer failed, the same open app can reuse that
complete answer for up to one hour when the search, question, cities and provider settings
match. It retries conversion without repeating that web research. This temporary recovery
memory is not saved across app restarts or new searches. Unsupported source links and incomplete
usage do not establish reusable verified city facts.

When reviewed public reference pages are available for your exact condition, Jobcu reads them
again and asks your chosen AI to compare their evidence, without buying hosted web searches
for that comparison. Supporting quotes must exist in those pages and identify the city.
Unknown facts still need research; a failed comparison keeps them unchecked. A measured
journey is requested only after a suitable reference city has been established. This does
not change your population threshold, journey limit or chosen AI effort.

For conditions about living near a particular kind of city, Jobcu first collects the jobs and
reads fuller ads where available. It then checks city facts for the workplaces those ads name,
sharing the work when several jobs need the same city. A city fact verified with sources is
kept for 90 days for the same request, also when you change the AI, so later searches don't
look it up again; after that it is checked again, and the earlier answer stays if the new check
can't settle it. A saved recovery keeps already verified city facts and checks the remaining
relevant ones.

If the nearest cities take too long to reach, Jobcu continues to other candidate cities. It
stops when one fits, all reachable candidates have been checked, or an existing limit/service
failure prevents completion. Completed journeys are reused; a successful connection is not
repeated merely to fill the other alternatives.
If a batch needs more Maps elements than remain in your allowance, smaller batches can still
finish within that same limit.

Missing original text, unsupported facts or an unavailable service can still leave checks
unfinished. Repeating a request cannot establish experience absent from your profile. Read
the specific explanation; quote-validation failures are distinguished from missing evidence.
Research claims also need supporting sources linked to that city's evidence. A page list or
an AI answer saying "yes" alone cannot confirm a condition.
The monthly usage meter includes the earlier search and its recovery requests together.

**What Jobcu understood** shows how it read your documents and, after a search, the choices
that search used. Before your first search, this button asks your AI to read the documents
and can use your provider allowance. It does not rewrite your CV or cover letter.

## 6. Read a job and decide what to do

Each job appears in its own box, with its title, employer, available location/date information,
a match score and reasons. The default order is **Best match**; choose **Newest** to sort by date.

![Two jobs: their scores, the reasons, the points for each part, and the links to apply](../images/results.png)

A score runs from **0 to 100**. A higher score means Jobcu judged the job a better fit from
the information it could read. It is not the chance that an employer will hire you. Read the
reasons as well as the number, including any **Maximum …** explanation. A maximum is a
ceiling: if the parts total less, the lower total is used. Each reason shows its own maximum.

Strong skills do not make up for a clearly unsuitable experience or responsibility level.
When that level is clearly different, the total is limited to 80; when it is very far off,
the limit is 65. A small gap gets the usual points reduction. The card explains the limit.

For a required language, being two levels short limits the total to 80 (for example, you have
A2 and the job asks for B2). Being three or more levels short limits it to 75 (A2 versus C1
or C2). The language points still reflect the gap. Desirable languages use the smaller points
deduction. When several score limits apply, the lowest maximum wins; a maximum never raises
the total above its points.

The main work matters before general skills or graduate level. Jobs with gaps in their main
work or a neighbouring specialisation have a maximum score of **80**; related work with
substantially different duties has a maximum of **60**. Shared tools or a shared industry do
not make different daily work a direct match. Lower applicable limits still win.
When totals tie, **Best match** compares the weakest scoring part, then posting date.
**Newest** continues to sort by date.

![A job whose different daily work limits its score: the card names the limit and why](../images/job-limit.png)

For mandatory requirements such as technical/domain knowledge, practical skills, current
student enrolment or a professional licence, Jobcu compares the stated requirement with the
facts in your profile. A supported mismatch limits the score and names the requirement. Missing
information is shown as **could not be confirmed**; it does not prove that you are ineligible.
A summary or excerpt may omit other requirements even when its visible duties match well. Open
the original ad before applying.

![A job with a requirement the CV doesn't show, under Needs checks](../images/job-checks.png)

Work permission is read once from your documents for each country they mention: whether you
can work there now without an employer sponsoring a visa, and whether that right lasts. An ad
that needs the right to work without sponsorship is compared with that. When your documents say
you would need sponsorship, or the ad wants no sponsorship "now or in the future" and your right
is time-limited (for example a two-year visa), the score is limited to **55**. Eligibility for a
visa is not the same as already holding it, and a country your documents don't mention stays
**unclear** rather than a mismatch.

If a requested location fact or journey remains uncertain, location/preferences points are
limited to **8 of 10**. The job stays available with an explanation. Resolving or disabling that
condition restores its original preference points; a successful trip does not confirm other
facts about the city.

New searches use the current scoring rules. Saved results keep the scores from their search;
updating Jobcu does not silently re-score them or use AI on its own.

UK postings receive a **five-point deduction** unless the vacancy explicitly offers visa
sponsorship. The deduction applies after score maximums and is shown separately from the
rubric parts. An employer's sponsor licence, relocation help, a general company policy or
your eligibility for an independent visa does not confirm sponsorship for this vacancy.
Conditional or unsupported offers keep the deduction. A sponsorship offer does not guarantee
an individual visa decision. Unresolved security or nationality eligibility is explained
separately; a screening requirement alone does not prove that you cannot qualify.

**New** means Jobcu has not shown that vacancy before. An employer can have several openings
with the same title in the same town. Jobcu keeps different references on that employer's
job system separate, so an old **Not interested** choice does not hide a new opening.
When names match several remembered vacancies, Jobcu keeps the uncertain match separately;
check the original ad before applying twice. Your earlier saved history is preserved.

Use these buttons to keep track of jobs:

| Button | How to use it |
|---|---|
| **Open job** | Open the advertisement in another browser tab. Read the full requirements and follow that site's application instructions. The button names where it goes: **Employer's site** (or **Employer's site, found online**, which Jobcu looked up for a good job that was only on job sites) opens the employer's page directly; another site's name means Jobcu first checks that page and skips it when it only passes you on. |
| **Save** | Mark a job to read later. Click **Saved** above the job list to find your saved jobs. Click the job's **Saved** button again to remove the mark. |
| **Applied** | Mark a job after you have applied yourself. It does not submit an application. Click **Applied** above the list to see these jobs. |
| **Not interested** | Hide a job you do not want. Tick **Show hidden**, then click **Undo Not interested** if you change your mind. |
| **Application link problem** | If you tried an application link and cannot use that site, choose this button and exclude the link you tried. Jobcu remembers the exact link on this computer. |
| **Excluded links** | View links you excluded and click **Undo exclusion** to allow one again. This button stays above the list even when an excluded job disappears. |

Known CV-Library application links are excluded, because CV-Library accepts only UK residents.
Jobcu uses another saved link for the same vacancy where available; otherwise it leaves the job
out with a reason in Search details. A redirect that conceals its destination cannot yet be
checked, and another site may still have its own registration rules.

If you exclude a link, Jobcu offers another saved link only when it belongs to the same matched
vacancy. If no usable alternative remains, the job is left out and counted in **Search details**.
Saved and Applied jobs keep their marks and scores. Other links on that site remain available.
An alternate site may still have its own application restrictions; check it yourself.

Undo brings a link back where the original saved result still contains it. If a later search
already left the vacancy out, run your next search when ready to find it again. Reporting and
undo use no AI allowance. For recognized Adzuna advertisements, the report survives changes
to tracking codes for the same ad. A different or unrecognized route needs its own report;
other vacancies and independent employer links stay available. Jobcu already excludes
known CV-Library destinations; an unknown redirect shows
**Adzuna opens another job site; destination not verified**. Adzuna supplies that forwarding
link and requires Jobcu to keep it. When an employer link was independently collected for the
same job, Jobcu opens that employer link directly and keeps Adzuna under **Also on**. This works
on saved cards too; it does not change your saved history or contact the destination in advance.

Before scoring, Jobcu looks for recent full text already stored on your computer. If it still
needs the full ad, it prefers the employer's original and can try another matched copy through
an available source. This uses the same source limits; it may take longer when the first copy
is incomplete or unavailable. It does not start another search. Scores are worked out afresh
for each new search. If full text still cannot be read, the job stays with its summary warning.
When a verified employer page supplies a complete ad after a summary was scored,
Jobcu can check the score again using that ad. This can use more AI. The score
can rise or fall. If the check fails, the card explains that the earlier score
still uses the summary.
Some original pages put duties, skills and requirements in separate sections. Jobcu keeps
those sections together for scoring, including stated language, experience and work-permission
requirements. It preserves words such as “preferred” and alternatives such as experience
instead of a degree. Missing requirements remain unknown. This uses the page already being
read; it does not add a separate AI request to recover text that page supplied.
When a reader's evidence rules are corrected, Jobcu refreshes incompatible cached details
within your existing source limits. It does not reuse metadata known to have been parsed
incorrectly; unchanged readers and corrected warm caches still reuse their full text.

Read warnings on a job before making a decision:

- **Needs checks** opens the missing or estimated evidence for that job in one place,
  including on older saved cards. Its visible label means checks remain unfinished; expanding
  it shows every distinct explanation. Verified facts and clear failures remain visible.
  A note that requirements were read online is information; it does not mean they were met.
- **Scored from a short summary** or an excerpt warning means Jobcu did not read the whole
  advertisement. Important requirements may be missing; open the original job to check.
- **AI estimate**, **not checked**, or **couldn't be checked** means that detail is uncertain.
  Check the original ad or relevant travel information yourself.
- **Partly checked** means some evidence is still uncertain. A measured journey does not prove
  another requirement about the destination city; read the note beside the condition.
  **Search details** also explains missing destination facts. Jobcu now waits for verified
  eligible cities before requesting travel times. A previously measured journey cannot prove
  an unchecked city fact. The job remains available with **Needs checks** while that evidence
  is missing, and the condition remains retryable. Resolved condition warnings disappear when
  you recheck the condition; unrelated source warnings remain.
  When your condition names cities or a minimum population, Jobcu first calculates which
  cities qualify for that part, then checks the remaining fact for cities relevant to the
  collected workplaces. It keeps
  supported answers when others are missing. A confirmed suitable city can qualify a job;
  an unchecked alternative cannot be treated as either suitable or unsuitable. **Edit →
  Reference city checks** shows the individual findings. **Try to check it again** can recheck
  partial findings. A new search researches these facts afresh; unchanged box readings can
  still be reused. Individual findings and their cited excerpts stay with your saved result;
  full background research answers are not kept as a hidden cache.
  When reviewed official tables are available, Jobcu can read the relevant complete rows
  before buying another web research request. It still checks current source text and needs
  evidence for the whole requested city; selecting a table does not prove that city qualifies.
  A reviewed comparison also needs citations to each required source, including the deciding
  city data. A boundary description alone cannot establish a separate measurement about it.
  Where a reviewed table supports exact totals, Jobcu can add its numbers on your computer
  before asking the AI to interpret them. These figures are labelled as local calculations
  and keep a link to the original table. They still need the right city, date and definition.
- Jobs under **Posting date unknown** may be older than your chosen posting window.
  **First seen by Jobcu** is when Jobcu first found a job, not necessarily when it was posted.
  Check the original posting date and application deadline where available.

Greenhouse employer feeds now include original full text when supplied. Missing original dates
still need their separate check. Existing saved searches keep their evidence and scores.
Within one search, identical successful Google Maps journeys are reused even when another job
needs a different set of destinations. Unfinished journeys remain retryable. Google journey
times are not reused for a later search under its current storage terms; labelled AI estimates
have a separate 30-day memory. No broader posting window or extra search is needed to install
these changes.

Different dash styles in otherwise matching titles or employer names are treated as word
separators, so copies can share one card and assessment. Different workplaces, employer vacancy
IDs and conflicting original ads still keep jobs separate. Existing marks and history remain.

**Left out by your conditions** shows jobs excluded by a location condition. These jobs were
not scored. If a condition was misunderstood, use **Edit** as described above.

If there are few or no matches, open **Search details** to see which sources worked and
whether a limit reduced the search. See [Few or no jobs](troubleshooting.md#i-see-few-or-no-jobs).

**Search details → Extra employer titles** explains the early check for titles the search
words missed. **Unreviewed** titles are kept for normal matching; they have not been judged a
fit. You can also see early rejections and rate sampled titles in **Settings → Review results**.
**Ads found** now counts what each source collected, before those rejections. Earlier searches keep their
original counts. Retaining unknowns may use more AI in later matching; your existing scoring
and monthly limits still apply.

## 7. Finish and use Jobcu again

Close the text window that opened when you started Jobcu. On Mac, choose **Terminate** if
asked. Close the Jobcu browser tab too. Closing just the browser tab does not stop the app.

Next time, double-click the same start file. Your keys, documents, settings and marked jobs
are kept on this computer. Check your search choices, then run another search when you want
new results. You only need to replace documents or change settings when something changes.

**Results from**, at the top of the search card, lists your earlier searches by date and posting
window. Pick one to see its results again as it finished; your marks (saved, applied, hidden) show
as they are now. Changing conditions and retrying checks work on your latest search only. Jobcu
keeps the results of your last 90 searches.

When your profile and search conditions stay the same, **Seen before** marks an earlier
job or repost whose date still fits the new window. It appears once, with its score and your
current marks, even if the site no longer returned it. Jobcu checks the original saved date.
A day that overlaps the cutoff is marked **Posting time unknown**. An undated job cannot
carry forward. Earlier jobs with an unresolved workplace still wait for location evidence.

**Settings → Review results** is optional (formerly the **Score check** tab). It keeps a sample
for you to rate as a good, okay or poor fit before showing Jobcu's score. This helps compare its judgement with
yours. You can use Jobcu without filling it in; ratings remain private on your computer.
Ratings do not automatically train the AI or change scores.

## Clear data and start fresh

Choose the smallest reset you need; each shows a confirmation before deleting anything.
Nothing is cleared just by opening the confirmation. Finish or stop any search first, and wait
for other actions such as uploads or connection tests to finish. Reset itself makes no paid calls.

| Control | Removed | Kept |
|---|---|---|
| **Search → Clear search data** | Search text and extra note, history/results, Saved/Applied/hidden marks, excluded links and search caches | Uploaded documents, review samples/ratings, settings/filter choices, keys and usage counters |
| **Settings → Review results → Clear review sample** | Sampled ads, ratings and notes | Search results, marked jobs, documents, settings, keys and counters |
| **Settings → Reset Jobcu data** | Both groups above and all other files in Jobcu's data folder, including uploaded document copies, logs and private assistant review records/checkpoints | Saved settings/filter choices, keys, assistant permissions and usage counters |

Deleted data cannot be restored through Jobcu. A full reset means uploading your documents again
before the next search. Your original documents and separate backups outside Jobcu's data folder
are not deleted. This does not promise secure erasure from SSDs or operating-system snapshots.
Usage counters stay because deleting search data does not undo provider charges or site requests.
Clearing search data also forgets document understanding, previously found employers, full-ad
readings and AI journey estimates. The next search may repeat paid AI work. To run another
normal search, use **Start search** without clearing data unless you want that deletion.
After clearing search history, previously seen or hidden jobs can appear again and their New
badges start fresh. Your posting-window and filter choices still apply to the next search.
Other open Jobcu tabs reload after success. If a reset cannot finish, some data may be cleared;
reload and repeat the same reset. Do not assume an error means nothing was deleted.
