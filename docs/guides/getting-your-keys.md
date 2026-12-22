# Set up your keys

Jobcu uses an AI service to understand your documents and compare them with job ads. Before
searching, you choose that service and connect it: with an **API key**, a secret code made on the
service's website, or by using a ChatGPT, Claude or Gemini plan you already pay for.

## Which AI to choose

| If you | Choose | Cost |
|---|---|---|
| pay for ChatGPT Plus or Pro | **ChatGPT plan (your subscription)**: sign in, no key | Nothing extra |
| pay for Claude Pro, Max or Ultra | **Claude plan (your subscription)**: through your own Claude Code | Nothing extra |
| have a Google AI plan (Plus, Pro or Ultra) or personal Google account | **Gemini plan (your subscription)**: through your own Antigravity CLI (`agy`) | Nothing extra |
| want the cheapest pay-per-use setup | **Google (Gemini)**, then **Use the recommended setup** | About $1–2 for a one-day search |
| already use another AI service | **Anthropic (Claude)**, **OpenAI**, **OpenRouter**, **Xiaomi (MiMo)** or **Other API** | That service's prices |

[What Jobcu costs](costs.md) compares them, with the free options.

<img src="../images/settings-ai.png" alt="Choosing the AI provider and model in Settings" width="600">

You do not need a Jobcu account. You do need access to your chosen AI provider, which may
require an account, an allowance or billing setup with that company. Read its current prices
and data-use terms: the necessary text from your documents and search goes to that provider.

Keep your key secret. Paste it only into the matching key box in Jobcu, never into chat,
GitHub or a screenshot. After saving, Jobcu hides it and shows only its ending characters.

## Connect your AI service

**Provider** means the company or service supplying the AI. **Model** means the AI version
you choose from that provider. Jobcu lets you choose both; it picks one only when you ask.
Use the provider's descriptions, current prices and your account's access to decide.

**Use the recommended setup**, at the top of **AI provider**, chooses in one step what Jobcu
measured as the best value for quality and cost: Google's Gemini 3.8 Flash for every step, the
half-price Flex processing with recovery of interrupted connections, and Google's free web
searches shared across the month (see [Control usage and cost](#control-usage-and-cost)). Your
other keys, limits and prices stay as they are. You still need a Google AI Studio key: save it
as in step 4 below and test the connection.

1. Open Jobcu and click **Settings** at the top of the page.
2. Under **AI provider**, select your chosen service. The key and model boxes appear below it.
3. If you do not have a key, click **Create one on the provider's website**. This opens its
   website in another tab. Follow that service's instructions to create an API key, and copy
   the complete key. You can also use the links below.
4. Return to the Jobcu tab. Paste the key into **API key** and click the **Save** button beside
   that box. **Saved (ends in …)** confirms that the key is stored. You do not need to enter
   it again every time you open Jobcu.
5. Click **Load model list**. Wait for the message below the Model box, then click inside
   **Model** and choose a model available to your account. If your provider gives you a model
   name instead, type that exact name. Loading the list does not choose a model automatically.
6. Leave **Advanced AI settings (optional)** closed for a basic setup.
   Click the **Save** button below the model settings. This saves your provider and model
   choice separately from the key you saved in step 4.
7. Click **Test connection** and wait for its message. This sends a small request to the AI
   and can use your allowance or paid credit. If it reports a problem, follow
   [AI connection help](troubleshooting.md#my-ai-connection-test-fails) before searching.

| Provider | Key website or instructions |
|---|---|
| Anthropic | [Claude Console](https://platform.claude.com/settings/keys) |
| Google | [Google AI Studio](https://aistudio.google.com/apikey); [key instructions](https://ai.google.dev/gemini-api/docs/api-key) |
| OpenAI | [OpenAI API keys](https://platform.openai.com/api-keys) |
| OpenRouter | [OpenRouter keys](https://openrouter.ai/settings/keys) |
| Xiaomi (MiMo) | [MiMo API platform](https://platform.xiaomimimo.com/) |
| Other | Use the instructions from the service you chose. See below. |

A successful connection test means Jobcu can send an ordinary AI request. It does not prove
that the model can research the web. Web research can need different account permissions
and can cost extra. If it is unavailable during a search, Jobcu explains, continues the work
it can do, and labels details it could not check. A later search tries research again.

### Use your ChatGPT plan instead of a key

With a ChatGPT Plus or Pro plan, Jobcu can use your plan's included usage instead of an API
key. You sign in with OpenAI's **Sign in with ChatGPT**; there is no key to copy.

1. In **Settings**, under **AI provider**, choose **ChatGPT plan (your subscription)**.
2. Click **Continue with ChatGPT**. OpenAI's page opens in your browser: sign in, and approve
   Jobcu's request to use your plan. OpenAI then brings you back to Jobcu's Settings.
3. Click **Load model list**, choose a model, click **Save**, then **Test connection**.

Every AI step then runs on your plan, web research included: Jobcu never mixes a plan with a
paid API key. Jobcu doesn't charge anything for plan use, and Jobcu's own spending limits don't
apply to it; your plan's usage limits do. To be sure plan use never costs money, keep **use
credits after limits** off for Jobcu in [ChatGPT's usage settings](https://chatgpt.com/settings/usage).
When a search reaches your plan's usage limit, Jobcu keeps everything it found and continues
by itself once your plan allows requests again; **Manage usage** opens the same page.

A work or school ChatGPT workspace may not allow plan use in other apps. **Sign out** ends
Jobcu's access at OpenAI and removes the sign-in from this computer; you can also disconnect
Jobcu in ChatGPT's settings. **Use another ChatGPT account** adds a second account, and the
account list switches between them. OpenAI explains plan use in other apps in its
[Help Center](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites).

### Use your Claude plan instead of a key

With a Claude Pro, Max or Ultra plan, Jobcu can use your plan's included usage instead of an API
key. Jobcu does this through **Claude Code**, Anthropic's own program, running on your computer
and signed in with your Claude account. Anthropic allows this; it doesn't allow other apps to
sign in to Claude themselves, so Jobcu never asks for your Claude password and never sees your
sign-in.

1. Install Claude Code with [Anthropic's installer](https://code.claude.com/docs/en/setup).
   On Windows, use the installer rather than npm; Git for Windows is optional (Jobcu doesn't
   need it).
2. Open a terminal (Terminal on a Mac, PowerShell on Windows), type `claude auth login` and press
   Enter. A Claude page opens in your browser: sign in with the Claude account that has your
   plan. If the terminal answers that it can't find `claude` (Windows: "not recognized"), type
   the command Jobcu's Settings shows instead: on a Mac usually `~/.local/bin/claude auth login`,
   in PowerShell `& "$env:USERPROFILE\.local\bin\claude.exe" auth login`. The installer puts
   Claude Code in a folder a new terminal doesn't look in.
3. In Jobcu's **Settings**, under **AI provider**, choose **Claude plan (your subscription)** and
   click **Check again** if it doesn't say "ready" yet.
4. Click **Load model list**, choose a model, click **Save**, then **Test connection**.

Every AI step then runs on your plan, web research included: Jobcu never mixes a plan with a
paid API key. Jobcu uses only the models your plan includes (Opus, Sonnet and Haiku), never Fable
models or fast mode, which can cost extra on a plan. Jobcu's own spending limits don't apply to
plan use; your plan's usage limits do, and Jobcu shows how much of them is used. When a search
reaches your plan's limit, Jobcu keeps everything it found and continues by itself once your
plan allows requests again. To be sure plan use never costs money, keep **extra usage** off in
[Claude's usage settings](https://claude.ai/settings/usage). If it is on, Jobcu stops when your
plan is close to its limit, before Claude could charge you, and continues after the reset.

Your plan's limits are shared with your own use of Claude and Claude Code. To stop Jobcu using
your plan, choose another provider; signing out of Claude Code (`claude auth logout`) also stops
it.

### Use your Gemini plan instead of a key

With a personal Google account (Free, or a Google AI Plus, Pro or Ultra plan), Jobcu can use your
Antigravity Gemini allowance instead of a paid API key. Jobcu does this through **Antigravity CLI**
(`agy`), Google's own program, running on your computer and signed in with your personal Google
account. Google does not allow unlisted apps to sign in directly to a Gemini plan, so Jobcu never
asks for your Google password and never sees your sign-in.

1. Install Antigravity CLI with [Google's installer](https://antigravity.google/docs/getting-started?tab=cli).
   On Windows, use the installer rather than a script shim.
2. Open a terminal (Terminal on a Mac, PowerShell on Windows), type `agy login` and press Enter.
   Sign in with your personal Google account on the page that opens in your browser (not a Google
   Cloud Pay As You Go project or Gemini API key). If the terminal says it can't find `agy`, type
   the full command Jobcu's Settings shows instead.
3. In Jobcu's **Settings**, under **AI provider**, choose **Gemini plan (your subscription)** and
   click **Check again** if it doesn't say "ready" yet.
4. Click **Load model list**, choose a single Gemini model (such as `gemini-helium` or
   `gemini-4-hydrogen` to make your allowance last longer, or `gemini-4-carbon` / `gemini-4-neon` on
   Pro or Ultra), click **Save**, then **Test connection**.

Every AI step then runs one at a time on your plan, web research included: Jobcu never mixes a plan
with a paid API key, strips Google/Gemini API-key and cloud environment variables, and disables AI
credit overages (`useG1Credits: false`) for every request it starts. To be sure nothing is ever
billed outside Jobcu either, keep **Use AI Credits** off in Antigravity's `/config`. Jobcu deletes
each conversation thread it creates so it doesn't clutter your Antigravity history. When a search
reaches your plan's limit, Jobcu checks the reset time, keeps everything it found and continues by
itself once your quota refreshes.

Your allowance is shared with your own Antigravity sessions. Like the native Gemini API, Antigravity
CLI's web search returns Google redirect links that name no page, so direct employer-posting
look-ups are skipped automatically after one check. Under Google's consumer Antigravity terms,
interactions may be used to improve Google's models unless you turn **Enable Telemetry** off in
Antigravity's settings. To stop Jobcu using your plan, choose another provider or run `agy logout`.

### If you choose OpenRouter

**OpenRouter** gives one key and one balance for many AI companies' models. Jobcu already
knows its address and format, so you only need a key and a model.

1. Choose **OpenRouter**, paste your key and click **Save** beside it.
2. Click **Load model list** and pick a model, or type its exact name from OpenRouter's
   website, such as `deepseek/deepseek-v4.1-flash-1017`.
3. Optional: add `@` and a host name to always use that host, for example
   `deepseek/deepseek-v4.1-flash-1017@fireworks`. Otherwise OpenRouter may choose a different,
   possibly compressed, copy of the model for each request.
4. Click the **Save** button below the model settings, then **Test connection**.

Jobcu asks OpenRouter only for hosts that keep no copy of your documents, don't train on them
and honour Jobcu's answer format. If none of a model's hosts qualifies, the test says so;
choose another model. Jobcu has no online research through OpenRouter: to keep online checks,
choose a separate **Online research provider** (see below).

### If you choose Other

**Other API** accepts three common API formats, including compatible services
running on your computer. It is not limited to Gemini or one subscription. Get the address,
model ID, supported format and thinking controls from the service's current instructions.

1. Choose **Other**, enter **Provider address**, and save its key if required. Use the base
   address, without the final `/chat/completions`, `/responses` or `/messages`. Use HTTPS for
   remote services; local services may use their documented local HTTP address.
2. Open **API format and advanced settings** (it opens automatically for Other). Select
   **Chat Completions**, **Responses** or **Messages** as documented. A Messages base can include `/v1`; Jobcu avoids duplicating it.
3. For Chat Completions, choose the documented **Reasoning control**. **Send the selected
   effort** sends medium by default. **Enable thinking** sends an enabled-thinking request,
   with depth controlled by the provider. **Provider default** makes no effort request and
   reports that effort is unconfirmed; older saved custom configurations keep this behavior.
   If the service lacks medium, its **Native value for medium** can explicitly be high/max.
   These mappings are disclosed; they do not prove equal reasoning or quality.
4. Enter the exact **Model**, **Save**, then **Test connection**. A rejected custom thinking
   control stops the request; Jobcu does not quietly switch it off. Check the selected format
   and controls rather than replace the key blindly. Some models lack required structured
   output even when their service supports this API format.

For OpenRouter, choose **OpenRouter** instead; it needs no address or format.

Custom API formats do not automatically include online research. Use the separate option
below to preserve it. A connection test does not prove matching accuracy, research access,
permission for this use or subscription capacity.

### Use a separate provider for online research

Optional: keep a provider with cited web search while using a different main API for document
reading and scoring. Existing one-provider setups continue to work without this option.

1. Open **Advanced AI settings (optional)** and find **Online research**.
2. Choose **Online research provider**. Leave **Same as main AI** for the existing behavior.
   A separate provider must be one of the supported native Anthropic, Google, OpenAI or Xiaomi options.
3. Enter its exact **Online research model** and save its **Research provider API key**.
   If that provider's key is already saved, the same masked key is used. Enter it only in Jobcu.
4. Click the main **Save** button. **Test research connection** checks that model's ordinary
   generation and may cost a small amount; it does not make a web search or prove tool access.
5. During searches, online research uses that provider; subsequent structured extraction still
   uses the main AI. Necessary text goes to the relevant chosen providers. Both appear in
   usage and share Jobcu's limits; their service charges/allowances remain separate. When
   research is refused, Jobcu labels uncertainty rather than silently switch to another API.

## Control usage and cost

AI services may charge when you test a connection, read documents, search or apply corrected
conditions. Your provider's own usage or billing page is the reference for actual charges.
Allowances and prices can change; check them before enabling paid use.

In Jobcu's **Settings**, scroll to **Usage and limits**. It shows what Jobcu has used.
These terms appear there:

- **Tokens** are small pieces of text the AI reads or writes. Providers often price AI work
  by the number of tokens.
- **Web look-ups** count the searches your AI provider reports. One AI request can perform
  several searches.
- **Jobs scored** are job ads the AI has evaluated against your background.

New installs have no per-search scoring or AI web look-up cap. To choose an optional limit,
enter an amount under **Limits**, then click **Save limits**. Existing saved choices are kept.
Per-search limits control when Jobcu asks whether to do more work. Monthly limits stop
further AI work when Jobcu's recorded usage reaches them. A blank box means **No limit**;
it does not mean zero use or free use.
A web allowance controls whether further online checks can start. Some providers choose how
many searches to run inside one request, so that request can exceed the allowance before
Jobcu can ask. It is not a guaranteed cap on provider search charges.

**Free web searches a month at your research provider** keeps a free allowance free. Google
gives 5,000 free web searches a month with Gemini 3 and newer, counted in Pacific time; later
searches cost $14 per 1,000. Enter 5000 and each search gets an equal share of what is left this
month (a small part is kept back), looks up the most promising jobs first, and stops there: it
never pays for a web search. **Searches you plan a month** tells Jobcu how many searches share
the allowance; a 48-hour search counts as two and a 72-hour search as three ([how sharing works](costs.md#how-jobcu-makes-free-allowances-last-the-month)).
Conditions that needed a web check after the share was used stay **not checked** and can be
retried later. Settings shows how many free searches are left. Jobcu counts only searches it made
itself; other use of the same Google project also takes from the allowance.

Prices are optional for searching. For a money estimate, add your model's prices:

1. Under **Prices**, click **Add a model**.
2. In the new row, select your provider and enter the same model name you chose above.
3. Copy that model's current prices from the provider's pricing page. **In, per million** is
   the price for one million tokens sent to the AI; **Out, per million** is the price for one
   million tokens it returns, including thinking. Add **Cached in, per million** and
   **Search, per thousand** when applicable. Search units are the provider's queries or tool
   calls. A blank optional rate means unknown; zero means a confirmed zero rate. Use the same
   currency, such as USD or EUR, for all models.
4. Click **Save prices**. If you use a second model, add and save its prices too.

The **Monthly estimated cost limit** checks recorded usage against these prices before each
request, including retries. Completed usage is recorded before another queued request checks
the limit. With this limit set, Jobcu refuses requests whose model or applicable
search prices are missing, or whose price table mixes currencies, and names what is missing.
A price you save while a search runs applies to its next request. A request already sent can
finish before the limit takes effect; concurrent requests can cross the estimate together.

Estimates include entered search fees and cache discounts, before shared free allowances, taxes
and other service fees. Unknown cached-input rates use regular input prices and mark the result
incomplete. Missing usage cannot be reconstructed. The local ceiling cannot guarantee the
provider's final bill; use the provider's spending controls too and check their enforcement delay.

**Advanced AI settings** also has **How much the AI thinks**, with one choice for each kind of
step. **Small steps** are the many quick questions: checking titles and scoring each job.
**Careful steps** are the few that must not go wrong: reading your documents and places,
writing search words and checking things online. Low answers sooner and uses less of your
credit or plan; high takes longer and uses more. Jobcu's default is medium for both. A change
applies from your next search.

With Google (Gemini), **Advanced AI settings** offers **Half price, slower: Google Flex
processing**. Google then answers with the same model at half the token price when it has spare
capacity, so one request can wait several minutes and a search takes longer. When Google is too
busy, Jobcu tries again and then sends that request at the normal price; after repeated Flex
failures, the rest of that search uses normal processing. Flex is used only together with
**Recover interrupted AI connections**: Google can stop a queued Flex request midway, and only a
recoverable request can then be retried without paying twice. Usage appears as the model name with
**(flex)**. Without its own price row, Jobcu estimates it at half the model's normal token
prices; web search fees are not reduced.

Reducing cost should preserve full evidence and fresh matching. Jobcu already reuses unchanged
document understanding, bounded-age full ads and identical Maps requests within a search;
scores remain new. Thinking can be billed as output even when it is not shown. Failed requests
can incur charges without a usable answer, so the local estimate is not a complete invoice.
More credit does not by itself repair connection failures or per-minute throttling.

Jobcu retains usage received before a request fails. If complete usage is missing, **AI use
in this search** shows the affected requests and the money estimate is marked incomplete.
Zero known tokens then means the charge is unknown, not that the failed request was free.
Older unreported charges cannot be reconstructed from the local ledger. Clearing search data
keeps the monthly usage counters but removes run history/caches; it cannot reset a provider bill.
The [current failure/billing evidence](../SOURCES.md#billing-refusals-and-processing-evidence--2026-10-12)
explains the billing limits.

You can now return to **Search** and follow [How to use Jobcu](first-search.md#2-add-your-cv-and-cover-letter).
The extra keys below are optional and can be added later.

## Optional job-site keys

Adzuna, Reed and JSearch keys let Jobcu include ads from those services. Every other source needs
no key, so you can use Jobcu before setting these up. Adzuna's and Reed's keys are free; JSearch
has a free account too ([what each costs](costs.md#job-sites)).

<img src="../images/settings-sources.png" alt="The job sources in Settings: most need no key, and a few stay off until you choose them" width="600">

1. For **Adzuna**, [register for API access](https://developer.adzuna.com/signup), then find
   **Application ID** and **Application Key** under **API Access Details**. Give truthful
   information about your intended personal use.
2. In Jobcu, open **Settings → Job site keys (optional)**. Paste each Adzuna value into its
   matching box and click **Save** beside each one. Then click **Test Adzuna**.
3. For **Reed**, [request an API key](https://www.reed.co.uk/developers/jobseeker) and follow
   its instructions. Paste it into Reed's **API key** box, click its **Save** button, then
   click **Test Reed**.

Read the test message to confirm each connection worked. Keep these keys secret too.

Adzuna's free key comes with limits shown in your Adzuna account. Jobcu assumes the standard 250
requests a day and 2,500 a month, stays below them, and shares them over your searches: about 80
requests for a one-day search if you search every day.

Some sources' terms don't allow automated reading: the Bundesagentur für Arbeit, Gradcracker, and
career sites on Avature, Jobvite, Phenom and SmartRecruiters. They stay off until you tick them
under **Settings → Job sources**; each one's note says what its terms say, and ticking it means
you accept that for your own job search.

### Optional JSearch

JSearch reads Google for Jobs, which gathers ads from many job sites, so it adds jobs the other
sources miss, with their application links. Jobcu still checks each job's date, duplicates, your
place conditions and fit itself.

1. Create an account on [JSearch's page at OpenWeb Ninja](https://www.openwebninja.com/api/jsearch)
   and choose a plan. **Free** gives 200 requests a month with no card; **Pay As You Go** costs
   $0.005 a request with no monthly fee; monthly plans give more requests for a fixed price. Use the
   key from the OpenWeb Ninja portal: keys from RapidAPI don't work in Jobcu.
2. In **Settings → Job site keys (optional) → JSearch**, save the key. **Check JSearch account**
   reads your plan and allowance without searching for jobs; account checks cost no request.
3. Under **Settings → Job sources**, tick **JSearch**. Saving the key alone leaves it off; untick
   it to stop using it.

How much Jobcu uses:

- **Free account:** Jobcu shares the 200 requests equally over your searches until they renew on
  your account's own date. If you search every day, that is about 6 requests for a one-day search
  and 20 for a three-day one (never more than 40 for each day a search covers). It never goes past
  the free requests. [How allowances are shared](costs.md#how-jobcu-makes-free-allowances-last-the-month)
- **Paid plan:** up to 60 requests for each day a search covers, about $0.30 for a one-day search
  at Pay As You Go prices, billed by your plan. Fewer when Jobcu runs out of useful queries.

Jobcu sends JSearch only search words and the search country, never your CV, cover letter or place
text. When a promising job lacks its town or country, Jobcu can ask JSearch for the job's details
within the same allowance. A request JSearch may have charged is never sent twice: after a broken
connection or an unreadable reply, JSearch stops for that search and the other sources go on.
**Search details** shows what JSearch brought.

## Optional Google Maps

Google Maps can provide travel times when your search includes a travel-time condition.
Without a Maps key, Jobcu uses labelled AI estimates. You can leave this setup until later.

Google's price list gives 10,000 route-matrix elements a month free at its basic level, then $5 per
1,000. Jobcu's own monthly limit starts at 9,000 and is shared over your searches: about 300
elements for a one-day search if you search every day ([what it costs](costs.md#travel-times-optional)).

If you want Maps, follow these steps on Google's website and in Jobcu:

1. Open [Google Cloud](https://console.cloud.google.com/), create or select a project, and
   check its current billing requirements and prices.
2. Enable the **Routes API**, which supplies travel-time information.
3. In **APIs & Services → Credentials**, create a key and restrict it to **Routes API**.
4. Set request quotas and budget controls suitable for your limit. A quota limits requests;
   an **alerts-only budget does not stop spending**. Follow Google's
   [budget guidance](https://docs.cloud.google.com/billing/docs/how-to/budgets) and
   [Routes quota and billing guidance](https://developers.google.com/maps/documentation/routes/usage-and-billing).
5. Return to Jobcu. Under **Settings → Travel times (optional)**, paste the key into
   **Google Maps API key**, click **Save** beside it, then click **Test Google Maps**.

A successful message begins **Google Maps works** and describes a sample public-transport
journey from Freising station to Munich Hauptbahnhof, departing next Wednesday at 10:30 local
time. It checks that Jobcu can access the service; it does not prove travel-time accuracy.
The result is a whole journey that can include walking and waiting, rather than time spent
only on a train. Each network attempt for this test counts one route element against Jobcu's
monthly Maps limit; retries also count. A cached response adds no attempt. Google's billing
follows its own rules and the request may incur a charge under your account's terms.

If Maps reports a daily/monthly quota or a zero allowance, check **Routes API → Quotas** in
your Google Cloud project. Jobcu cannot change those account limits. Temporary throttling
can be retried within the app's allowance; an unidentified quota is shown without guessing
its reset time. When one way of travelling is refused that way three requests in a row,
Jobcu stops asking for it for the rest of the search, so refused attempts stop using your
allowance; its journeys stay unchecked or use labelled AI estimates. **Settings → Usage and limits** controls Jobcu's own monthly attempt limit,
which does not replace Google quotas or cover requests made by other apps.
A configured **Compute Route Matrix daily** cap can stop one search even when Jobcu's monthly
allowance remains. It differs from the per-minute rate and the **Compute Routes** operation.
Adjust only the diagnosed limit using actual usage and the agreed budget. A higher daily
limit does not enlarge Jobcu's monthly allowance, guarantee free use, or improve route accuracy.
An individual route can fail even when Google answers the request. Jobcu keeps other measured
times and labels unavailable journeys or fallback estimates; it does not turn a service error
into proof that a job is unreachable. The [usage guide](first-search.md#4-start-the-search-and-answer-any-questions)
explains these outcomes.

Maps charges depend on the number of journeys checked, the request features and your billing
account's available allowance. Collected job-ad counts are not a bill. Read the dated
[Maps price and cost-control evidence](../SOURCES.md#routes-billing) before
enabling paid use or increasing a limit. Jobcu's route limit counts attempts, including retries;
it is not a euro spending cap. Google combines account usage across projects, and its billing
month can differ from Jobcu's local counter. Do not rely on an alerts-only budget to stop charges.

Recurring failures need the specific quota/access cause, not an automatic purchase of a higher
tier. Follow [Maps quota help](troubleshooting.md#google-maps-keeps-asking-jobcu-to-slow-down).
Paying for extra requests can help an exhausted allowance; it cannot guarantee a timetable,
the fastest district connection, accurate AI scores or complete job coverage.

**AI Studio prepaid credit is for the Gemini API, not Google Maps.** Separately issued Cloud
promotional credit can have different eligibility and an expiry date; check the actual credit
grant. Do not assume that stopping Gemini moves its balance to Maps.

These service references were checked on 2026-10-07. Prices and account access still depend
on the services' current terms. Maps retry/quota handling was rechecked on 2026-10-09;
the dated evidence is in [SOURCES](../SOURCES.md#maps-request-limits-and-recovery).
Next: [How to use Jobcu](first-search.md).
