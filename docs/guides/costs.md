# What Jobcu costs, and how to keep it free

Jobcu itself is free and open source, and it has no account or subscription. The only parts that
can cost money are services you connect yourself: an AI service (always needed) and, if you want
them, a few job sites and Google Maps. This page shows which ones are free, which are cheap, and
how Jobcu makes free allowances last the whole month.

Prices below were read on the services' own pages on **6 December 2026**. They change; check the
linked page before you rely on one.

## In short

| You want | Do this | It costs |
|---|---|---|
| No extra money at all, and you already pay for ChatGPT, Claude or Gemini | Use your [ChatGPT plan](getting-your-keys.md#use-your-chatgpt-plan-instead-of-a-key), [Claude plan](getting-your-keys.md#use-your-claude-plan-instead-of-a-key) or [Gemini plan](getting-your-keys.md#use-your-gemini-plan-instead-of-a-key) instead of a key | Nothing extra: your plan's included usage |
| The cheapest pay-per-use setup | **Use the recommended setup** in Settings (Google Gemini 3.8 Flash at half price) | About $1–2 for a one-day search in one country (see [below](#the-ai)) |
| More jobs for free | Add the free [Adzuna and Reed keys](getting-your-keys.md#optional-job-site-keys) and JSearch's free account | Free |
| Travel times by public transport | Add a [Google Maps key](getting-your-keys.md#optional-google-maps) | Free within Google's monthly allowance |

## The AI

Jobcu needs one AI service. It reads your CV and cover letter, writes the search words, checks job
titles, scores each job and looks facts up online. Choose one of these:

| Choice | What you pay | Good to know |
|---|---|---|
| **ChatGPT plan** (Plus or Pro) | Nothing extra | You sign in with ChatGPT; there is no key. A one-day search used about 1 million tokens of plan usage in December 2026. The plan's limits are shared with your own ChatGPT use. |
| **Claude plan** (Pro, Max or Ultra) | Nothing extra | Jobcu runs your own Claude Code, signed in with your Claude account. The plan's limits are shared with your own Claude use; Pro's are the smallest. |
| **Gemini plan** (personal Google account, or Google AI Plus, Pro or Ultra) | Nothing extra | Jobcu runs your own Antigravity CLI (`agy`) one request at a time, signed in with your personal Google account. Limits are shared with your own Antigravity use; `gemini-helium` (and `gemini-4-hydrogen`) stretch the allowance furthest. |
| **Google Gemini** key (the recommended pay-per-use choice) | Per use. [Gemini 3.8 Flash](https://ai.google.dev/gemini-api/docs/pricing): $0.75 per million tokens read and $3.75 per million written until 31 December 2026, then $1.50 and $7.50. Half price with Flex. 5,000 web searches a month free, then $14 per 1,000. | Measured on real one-day searches in December 2026, at half price: about $1.70 for one country and $3.20 for three countries on Gemini 4 Hydrogen. Gemini 3.8 Flash's prices are half of Hydrogen's until the end of 2026 and the same from January 2027. |
| **Anthropic** key (Claude) | Per use. [Claude Haiku 5.5](https://platform.claude.com/docs/en/about-claude/pricing): $0.10 read and $0.50 written per million tokens; Sonnet 5.5 $2 and $10; web search $10 per 1,000. | Haiku is the cheapest model per token. In Jobcu's rating check (November 2026) it ordered jobs a little less well than Gemini. |
| **OpenAI, OpenRouter, Xiaomi MiMo** or another compatible service | Per use, by model | Check the provider's own price page. |
| **Gemini's free tier** (a Google AI Studio key without billing) | Free | Small daily limits and no web search: enough to try Jobcu, not for whole searches. |

**Tokens** are small pieces of text; a million tokens is roughly 750,000 words. Writing (output)
costs more than reading (input), and thinking counts as writing.

A search's cost grows with how much it covers: more countries, more job types, a longer posting
window or a long list of jobs to score all mean more AI work. After your first searches,
**Find matching jobs** shows what a search like your recent ones used.

## Job sites

Most of Jobcu's job sources are free and need no key:

- **Job boards and public services:** Arbeitnow, FreeHire, the Swedish and Norwegian job
  services, Le Forem (Belgium), Werken voor Nederland, service.bund.de, JobsIreland, jobs.ac.uk,
  EURAXESS, Teaching Vacancies (England) and NHS Jobs (England and Wales).
- **Employers' own career sites:** Workday, Greenhouse, Lever, SuccessFactors, Personio, Ashby,
  Recruitee, Teamtailor, Workable, Softgarden, Oracle, Eightfold and more, plus employers' own job
  pages. Jobcu reads them politely, following each site's rules.

Three job sites need a key:

| Site | Countries | Cost |
|---|---|---|
| [Adzuna](https://developer.adzuna.com/) | 10 European countries | Free key, no payment details. Its limits are shown in your Adzuna account; Jobcu assumes the standard 250 requests a day and 2,500 a month and stays below them. |
| [Reed](https://www.reed.co.uk/developers/jobseeker) | United Kingdom | Free key |
| [JSearch](https://www.openwebninja.com/api/jsearch) | Every supported country (it reads Google for Jobs) | **Free:** 200 requests a month, no card. **Pay As You Go:** $0.005 a request, no monthly fee. Monthly plans start at $25 for 10,000 requests. |

On a paid JSearch plan, Jobcu sends up to 60 requests for each day a search covers: about $0.30
for a one-day search, or $9 a month if you search every day.

A few sites' terms don't allow automated reading: the Bundesagentur für Arbeit, Gradcracker, and
career sites on Avature, Jobvite, Phenom and SmartRecruiters. They stay off until you switch one on
in **Settings → Job sources**, accepting that for your own job search.

## Travel times (optional)

With a [Google Maps](getting-your-keys.md#optional-google-maps) key, Jobcu measures public-transport
journeys for conditions like *within 50 minutes of Munich by public transport*. Google's price
list gives [10,000 route-matrix elements a month free](https://developers.google.com/maps/billing-and-pricing/pricing)
at its basic level, then charges $5 per 1,000; Google needs a billing account for this. Jobcu's own monthly limit
starts at 9,000, below the free allowance. Without a key, Jobcu uses labelled AI estimates instead.

## How Jobcu makes free allowances last the month

Free allowances renew once a month, but you search many times. Jobcu gives each search an equal
part of what is left, so the last search of the month gets as much as the first:

> a search's share = what is left this month × the days the search covers ÷ the search days
> still planned this month

A 24-hour search covers one day. A 48-hour search collects two days of ads (two parts), and a
72-hour search collects three days of ads (three parts). Tell Jobcu how often you search under **Settings → Usage and limits →
Searches you plan a month**: 30 for a search every day. Left empty, Jobcu goes by your searches in
the last two weeks.

![The free web searches and the searches you plan a month in Settings](../images/settings-free-shares.png)

With 30 searches planned and nothing used yet, one search gets:

| Free allowance | A month | One 24-hour search | One 48-hour search | One 72-hour search |
|---|---|---|---|---|
| JSearch Free | 200 requests | 6 requests | 13 requests | 20 requests |
| Adzuna | 2,500 requests (Jobcu uses 2,400, at most 240 a day) | 80 requests | 160 requests | 240 requests |
| Google web searches with Gemini | 5,000 searches (Jobcu keeps 150 back) | 162 searches | 324 searches | 485 searches |
| Google Maps route elements | 10,000 (Jobcu's default limit is 9,000) | 300 elements | 600 elements | 900 elements |

What a search doesn't use stays for the next ones, and a share never goes past what is left.
When a search has used a share, it stops using that service: anything left unchecked is labelled
and can be retried later. For Google's free web searches, enter **5000** under **Free web searches
a month at your research provider**; Jobcu then looks up the most promising jobs first and never
pays for a web search.

## Keep spending under control

1. **Use a plan if you have one.** A ChatGPT, Claude or Gemini plan costs nothing extra.
2. **Otherwise, use the recommended setup.** One click in **Settings → AI provider** sets Gemini
   3.8 Flash at half price with Google's free web searches shared across the month.
3. **Set a monthly limit.** Under **Settings → Usage and limits**, a monthly token or cost limit
   stops further AI work when Jobcu's recorded use reaches it. Add your model's prices under
   **Prices** to see costs in money.
4. **Set a limit at the provider too.** Jobcu's limits check before each request; the provider's
   own spending controls are the final protection.
5. **Search what you need.** A daily 24-hour search in the countries you want costs much less than
   a weekly search everywhere.

Jobcu's usage figures are estimates, not your bill: the provider's own billing page decides. The
[setup guide](getting-your-keys.md#control-usage-and-cost) explains each limit in detail.
