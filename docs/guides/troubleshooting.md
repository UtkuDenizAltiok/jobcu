# Help when something does not work

Find the problem below and follow its steps. Messages on the Jobcu page or in its text
window often explain what needs attention. Keep keys and personal documents out of chat,
screenshots and public reports.

## Jobcu will not open

Check that you unpacked the ZIP download and are opening the start file from the normal
Jobcu folder. Use **Start Jobcu.command** on Mac or **Start Jobcu.bat** on Windows.

If Windows asks which app should open the file, you opened **Start Jobcu.command**, the Mac
start file. Close the question and double-click **Start Jobcu** instead: Windows shows
**Start Jobcu.bat** under that name, without `.bat`.

If your computer blocks the file, follow the Mac or Windows instructions in
[Start Jobcu](install-and-start.md#start-jobcu). Only allow a copy you trust. Do not switch
off your computer's security protections. If the suggested option is missing, report what
the warning says and which computer you use.

If the helper **uv** could not be installed, check your internet connection and double-click
the start file again. Wait while it prepares; the first start can take a few minutes.

If the download link is unavailable, use the
[public Jobcu page](https://github.com/UtkuDenizAltiok/jobcu). No GitHub invitation is needed.

## The text window opened, but the Jobcu page did not

1. Leave the text window open. Check whether it is still preparing or showing an error.
2. If preparation has finished, open your web browser.
3. Type `http://127.0.0.1:8765` into the address bar and press Enter or Return.

If the page still cannot be reached, report the error message as described at the end of
this guide. Do not copy the whole text window or a private log into a public report.

## The page says Jobcu's engine is not answering

This usually means the part running in the text window has stopped.

1. Close the Jobcu browser tab.
2. Close any old Jobcu text windows; on Mac, choose **Terminate** if asked.
3. Double-click the start file again and wait for Jobcu to open.

Keep the new text window open while using the app. If an older version could not be closed
automatically, closing its Jobcu text window before restarting also resolves that conflict.

## My AI connection test fails

Open **Settings → AI provider** and read the message under **Test connection**.

- If the key is missing or rejected, click **Replace** beside the saved key, paste the complete
  key from the provider, and click the key's **Save** button. Do not paste it into a help message.
- If the model is unknown, click **Load model list**, choose a model your account can use,
  and click **Save** below the model settings.
- If the message says your allowance or billing access is missing, check that on the provider's
  own website. Jobcu cannot change your account or add credit.
- If a search reports a temporary rate limit, allow Jobcu's retry to run. If the allowance is
  exhausted, check the provider's usage page and when access becomes available again.
- For **Other**, check **API format and advanced settings** against the service's instructions.
  Responses, Messages and Chat Completions are different formats. A custom reasoning refusal
  stops the request; choose documented controls rather than expect Jobcu to turn thinking off.
  Old custom settings may report unconfirmed provider-default effort.
- If you configured a separate online research provider, its key/model are independent of the
  main connection. Use **Test research connection** for ordinary generation; actual online
  search access remains a separate capability. Saving settings makes no provider request.
- For **Claude plan**, the panel says what is missing. Install Claude Code with Anthropic's
  installer, or update it with `claude update` in a terminal; sign in with `claude auth login` (if the terminal says it can't find `claude`, type the
  command the panel shows: on a Mac usually `~/.local/bin/claude auth login`, in PowerShell
  `& "$env:USERPROFILE\.local\bin\claude.exe" auth login`);
  then click **Check again**. If it says Claude Code is set up to pay per use, it is signed in
  to a Claude Console account: run `claude auth login` and sign in with your Claude account.
- For **Gemini plan**, the panel says what is missing. Install Antigravity CLI (`agy`) with
  Google's installer, or update it with `agy update` in a terminal; sign in with `agy login` (using
  your personal Google account, or the full command the panel shows if `agy` isn't on PATH); then
  click **Check again**. If it says Antigravity CLI is signed in with an API key, ADC or a Google
  Cloud account, run `agy logout` and then `agy login` with your personal Google account.

After correcting setup, click **Test connection** again. This can use provider allowance or
paid credit. See [Set up your keys](getting-your-keys.md) for the full setup steps.

Text in a reply does not always mean the provider finished. Jobcu keeps completed work but
does not accept an unfinished reply as completed evidence. Reported usage from cut-off or
refused replies remains in the budget summary. A usable completed answer can still have
missing usage; its cost estimate stays incomplete rather than being shown as a known free call.

## JSearch is off or stopped

Saving its key does not enable it. Tick **Settings → Job sources → JSearch** when ready. Use a
key from the OpenWeb Ninja portal; keys from RapidAPI don't work. **Check JSearch account** reads
your plan and allowance without searching for jobs.

On the Free account, an allowance note means this search's share, or the month's 200 requests,
has been used; the requests renew on your account's own date, and the other job sources still
run. On a paid plan, Jobcu uses up to 60 requests for each day a search covers. **Search details**
shows what JSearch brought. The count beside JSearch in **Job sources** (**credits reserved**)
includes interrupted attempts, so it can differ from the provider's meter. Jobcu never upgrades
your account or resends a request JSearch may have charged: after a broken connection or an
unreadable reply, JSearch stops for that search and the jobs already received are kept. The next
search uses it again.

## My document will not upload

For a CV, use PDF (`.pdf`) or Word (`.docx`). For a cover letter, you can also use plain text
(`.txt`). The older Word `.doc` format is not accepted. Each file must be no larger than 10 MB.

If Jobcu says it cannot find readable text, the file may be a photograph or scan. Export a
PDF or Word copy directly from the original document editor, then upload that copy. For a
password-protected PDF, use a copy without a password.

When the upload works, your file name appears beside **CV** or **Cover letter**.

## Find matching jobs is unavailable

Look at **Make Jobcu yours** and the message below the search button. You need your AI
setup, a CV and a cover letter. Most AI providers need a saved key and model. Complete the
missing item. If another search is still running, wait for it to finish or click **Stop**
before starting a new one.

If clicking the button asks you to choose a job type, tick at least one box under **Job types**.

A reached local AI limit is checked before a new search collects jobs. Cached document or
location understanding does not bypass this check. Read the readiness message under the search
button and the usage meters in Settings. This check uses saved usage and makes no paid test call.

An explicitly prepared extra evaluation allowance has its own meter and retains earlier spending.
It is separate from ordinary monthly use; deleting history or entering a new month does not reset
it. Its opening balance can include tests performed outside this app data folder. Incomplete
provider receipts remain visible, and the total provider usage list still includes every receipt.
A comparison whose required evidence capture is missing stays unstarted until preparation is fixed.

## The search seems to have paused

Look below the progress steps for a question about scoring more jobs or looking up more
information. Jobcu waits for your answer. Read the question and choose whether to continue
or **Show results now**. Continuing uses more AI; an **Always** choice also changes future limits.

If there is no question, read the progress notes for retries or a reported problem. You can
click **Stop** to cancel. Starting a new search can use AI again.

**The AI provider asked Jobcu to slow down** means temporary provider throttling, not necessarily
empty credit or Jobcu's monthly spending limit. Jobcu waits and sends remaining requests one
at a time. A provider retry note means Jobcu could not get a complete answer, because of a
connection problem or temporary service failure. It retries while preserving completed work;
repeated failures can still stop online checks. Buying more credit does
not by itself repair a connection failure. Missing details remain unchecked if recovery fails.
**Connection interrupted** means Jobcu did not receive a complete answer over its connection
to the AI service. The cause may be the network or the service; this message does not report
an empty balance. The incomplete-usage warning means some failed requests supplied no complete
usage receipt, so Jobcu cannot confirm their charges. It does not prove that they were charged.
This also applies when the connection closes quietly before the AI service confirms the
answer is finished. Jobcu keeps completed work and stops automatic repetition on that path
because the service may already have charged for the interrupted request.
If online research reports using search tools and then fails without complete usage, and your
paid limits stop work, Jobcu also stops automatic research on that provider/model path for
this search. This avoids buying the same research again with an unknown bill. Completed work
is kept and ordinary matching remains available. Check service and billing before choosing
**Retry incomplete checks**. Google does not bill a request it failed, so with Google such a
look-up is simply tried again and research goes on.
An unfinished or refused research answer does not count as confirmed evidence, even if the
provider returned some text. Available charges from that attempt still appear in usage;
missing usage remains marked incomplete. Supported provider tool ceilings use the search
allowance already granted in Jobcu and do not replace the provider's enforced spending cap.
The permanent retry note records what happened; it does not mean requests are still running
after **Search finished**. During a retry, the current step shows the wait. **Stop** cancels
retry waits and queued AI work; a request already sent can finish first.

For supported models, open **Settings → AI provider** and enable
**Recover interrupted AI connections using temporary provider storage** to keep a long request
running while Jobcu reconnects to the same request. It requires permission for
temporary provider storage of necessary request text, answers and usage. Jobcu retrieves and
deletes the record automatically; failed deletion can leave it stored for up to 55 days.
A recovery progress message refers to retrieving the existing answer, so it does not mean a
new paid generation was sent. Processing time and connection retry waits are recorded separately.
**Stop** requests cancellation before deletion. If cleanup fails, Jobcu retains a local ID and
tries again on subsequent requests or reopening. Closing the app abruptly can delay cleanup.
This option cannot restore a request whose creation response never supplied an ID, overcome
an account refusal or turn missing source evidence into verified facts.

Completed preliminary checks, scores and sourced notes are preserved when a later batch fails.
If formatting sourced notes fails, retrying that incomplete conversion can reuse the exact notes
without buying the research again. Changed inputs invalidate that reuse.

Job-site retry history appears once per host. A retry notice can remain after the site recovers;
read the final source report for missing coverage. A quota stop, a site refusing automated
access and a short feed history remain separate limitations. Repeated requests cannot repair
a permission restriction or make older jobs appear in a short feed.

Duplicate removal precedes full-ad reading. Later workplace research has a separate row.
After a stop, **Stopped before completion** identifies the interrupted row and **Not completed**
identifies steps that were never reached. A stop before scoring can produce no cards. The latest
attempt still survives reopening; it does not become an older search's results.

If the app closes unexpectedly after collecting and filtering jobs, reopen Jobcu.
It automatically looks for the last recovery copy of your latest search. It shows
recovered work as stopped. Checks since the last save and unfinished site retries
may be missing. Recovery alone uses no AI. If the app closed during collection
before the first save, a new search may be needed.

**Continue saved search** can finish an interrupted attempt that has saved candidates but no
cards. It keeps that search's identity and does not collect new jobs. Its confirmation explains
remaining AI use; after an interrupted request, check billing first. Completed online batches
survive a later interruption and are reused. Missing or unvalidated evidence stays unchecked.

If an AI answer gives contradictory comparisons or cites wording Jobcu cannot verify
for a requirement, Jobcu can check that comparison once more against the full ad and
your documents. This can use more AI. A missing fact stays unconfirmed. Jobcu keeps
the job and does not keep asking the same question.

The retry detail shows its number and limit, rather than an unnumbered repeating message.
Reference-city facts are checked in groups of up to eight, with group progress. Every candidate
remains represented: completed answers survive a later failed group, while unchecked cities
remain unknown. Exhausted connections stop further groups for that reference fact to avoid
repeating the outage for every group. After a particular online request exhausts its retries,
Jobcu does not restart the same request's retry allowance elsewhere in that search. Different checks and
countries, job-source readers and ordinary AI scoring remain available. A new search starts
fresh; this protection does not establish the network/provider cause or guarantee live recovery.

**A requirement could not be confirmed** means its comparison lacks sufficient supported
evidence; it is not proof that you lack the skill or qualification. Jobcu tolerates ordinary
bullet/list formatting when validating quotes, while keeping missing or changed facts unknown.
Saved results retain the messages recorded when that search ran.

**Monthly spending cap reached** is an account spending stop. Jobcu does not retry an explicit
cap refusal. Check the provider's billing page and the cap period; raising or lifting it can
allow further charges. Restoring service does not complete missing checks in an already saved
search. A generic **access refused** message can mean key permissions or billing/spending status;
the response alone does not prove which. Jobcu's estimated local ceiling is separate from a
provider's enforced cap, especially when some requests report incomplete usage.

**Credit depleted or payment required** is a billing refusal, so Jobcu does not keep retrying
it. Check the provider's billing page. Google explains that delayed cut-off can produce a
negative prepay balance which is deducted from the next top-up; its spend report can lag.
See [Google's billing guidance](https://ai.google.dev/gemini-api/docs/billing).
Clearing search data does not repair credit, quotas or connections. It removes history and
reusable caches, so the next search can need more work. Keep your data while fixing billing.
The [search guide](first-search.md#4-start-the-search-and-answer-any-questions) explains what
the final online stage checks. The selected posting window is ad age, not a search-duration limit.

## Jobcu says it could not save the search

Keep Jobcu open while you read any results still shown. The latest search or condition changes
may be lost if you close it; reopening Jobcu may show the earlier saved results instead.

Check that your computer has free disk space and that Jobcu can write to its data folder.
If the problem continues, follow [I still need help](#i-still-need-help). A new search uses AI
again and may incur further charges.

## Some details say not checked, or research is unavailable

Your model may answer ordinary AI requests without being able to research the web. A
successful connection test alone does not confirm web access.

Read the explanation in Jobcu and check your model/account's research support with the
provider. Jobcu continues what it can do and labels uncertain details. Read the original job
ad yourself before relying on a missing requirement or a travel estimate.

## I see few or no jobs

1. Click **Search details** to see whether sources were unavailable or a limit reduced the work.
2. Read **Understood as**. If Jobcu misunderstood a place condition, click **Edit** and correct it.
3. If your choices are too narrow, try a wider place, a longer **Posted within** window, or
   more job types. Change the search form and click **Find matching jobs** again.

A new search can use more AI. Jobcu does not cover every job site, so an empty result is not
proof that no suitable jobs exist. Check original ads for jobs with unknown dates or incomplete text.

## Google Maps keeps asking Jobcu to slow down

The retry warning can mean a temporary service problem or an account quota. Paying more does
not solve every cause. Read the final Maps note in **Search details**:

- **Jobcu's monthly route limit:** check **Settings → Usage and limits**. This is Jobcu's
  attempt allowance; changing Google billing alone does not change it.
- **Google daily/monthly/zero quota:** open your project in [Google Cloud](https://console.cloud.google.com/),
  then **Google Maps Platform → Quotas**, select **Routes API** and inspect the exhausted limit.
  Check **DistanceMatrix – ComputeRouteMatrix per-element quota per day** separately from
  its per-minute limit. Jobcu uses this matrix operation; the **ComputeRoutes** quota is
  different. A daily limit can stop one search while a monthly allowance is still available.
- **Temporary or unidentified limit:** check the project's quota/usage page and whether
  billing and **Routes API** access are active. An unidentified message does not establish
  when the limit resets. Keep account identifiers and raw error details private.
- **Key rejected:** check its Routes API permission and the project's billing/access setup.
  Use the [key guide](getting-your-keys.md#optional-google-maps); enter keys only in Jobcu.

Choose any increase from actual usage and current prices, with a spending limit and margin.
A Google budget alert is a notification, not a hard cap. Other projects on the same billing
account can use the same allowance; Jobcu cannot see their use. The dated
[service evidence](../SOURCES.md#routes-billing) explains the limits.
After correcting the specific problem, test once in Jobcu within your allowance; that test
may use paid credit. You do not need a new full search to test access.

Daily and monthly limits are separate: 9,000 elements over 30 days averages 300/day, while
450/day permits 13,500. Daily headroom can allow a busy search; the app's monthly allowance
still stops later calls when used up. Several sampled destinations can cost several elements
for one workplace. Jobcu already reuses identical requests within a search. A location alone
does not identify a journey: destination, transport mode and departure time matter. It does
not indefinitely reuse yesterday's Google travel time; timetables change and storage terms
restrict that cache. This preserves current evidence rather than promise an unverified saving.

Jobs without checked travel evidence need further checking. Current AI fallback times are
labelled estimates, and a long estimate can still exclude a job; sampled destinations
are also approximate. Extra paid usage alone does not establish that good jobs were retained
or that their scores are accurate.

## The Google Maps test gives an unexpected travel time

**Google Maps works** confirms access to the service. The sample is a public-transport journey
between named stations after the stated departure time; it can include walking and changing
trains, but not the wait for the first one. It is not a promise about a particular train.

For a job's travel condition, check the actual workplace address, destination and departure
time. By public transport Jobcu tries the main station, a calculated city-edge point and later
trains, unless you ask for the centre alone; other travel compares the edge and the centre. Other
districts can have faster connections; a town-centre origin can also differ from
the workplace. Do not change your key just because a duration is unexpected.

## I still need help

Describe which step failed, the short error message, and whether you use Mac or Windows.
Contact the person who gave you Jobcu, or use the repository's **Issues** page for a public
software problem.

To let someone you trust see how a search went, open **Settings**, scroll to **Get help** and
click **Save a copy for help**, then send them the file your browser saves. It holds your
searches and results with the reasons behind every score, settings, CV and cover letter and
Jobcu's log, but never your keys or sign-ins. If you noticed something, write it in the box above
the button first; it goes into the copy too. Never attach it to a GitHub issue: issues are public.

GitHub issues are public. Use fictional examples and do not include API keys, account details,
CVs, cover letters, search text, job results or raw logs. Crop screenshots to the error itself
only when no private information is visible.
