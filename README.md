# Jobcu

**Your own job search assistant, running on your computer.** Jobcu collects fresh job ads from job
boards, public employment services and employers' own career sites, removes duplicates, checks
each job against the places and conditions you describe in your own words, and scores it against
your CV and cover letter, with the reasons. You decide where to apply: Jobcu never applies for you.

![Jobcu's results: each job with its score, the reasons, the parts of the score and links to apply](docs/images/results.png)

<sub>Every screenshot here shows a made-up person and made-up jobs (see [Try it without keys](#try-it-without-keys)).</sub>

## What Jobcu does

- **Finds fresh jobs in 30 European countries.** It reads job boards, public employment services
  and the career sites of hundreds of employers (on Workday, SuccessFactors, Greenhouse, Personio
  and many more), and your AI names more employers for your kind of work.
- **Understands where you want to work, in your own words.** *Hamburg or Berlin*, *within 50
  minutes of a city centre by public transport*, *a university town*: Jobcu measures travel times
  (with Google Maps), knows town sizes from its own data, and has your AI look other facts up
  online, with the sources.
- **Scores every job against your CV and cover letter.** Role and skills, seniority, languages,
  requirements, place and wishes each get points and plain reasons, and Jobcu says when a
  requirement couldn't be confirmed or a gap limits the score.
- **Keeps the list clean.** One card for a job that ten sites list, only ads from the window you
  chose (the last 24 hours, for example), previous matches marked **Seen before**, and the employer's own
  link where it can find one.
- **Keeps your data at home.** Your documents, keys and results stay on your computer. There is
  no Jobcu account and no tracking.

## How it works

```mermaid
flowchart LR
  A["Your CV and<br>cover letter"] --> B["AI reads your profile<br>and writes search words"]
  B --> C["Job boards, public services<br>and employers' career sites"]
  C --> D["Duplicates, dates<br>and job types sorted out"]
  D --> E["Your place conditions:<br>towns, travel, facts"]
  E --> F["AI scores each job<br>against your profile"]
  F --> G["Your results,<br>best first"]
```

Each search shows these steps as it works, and keeps everything it found if you stop it.

<img src="docs/images/search-steps.png" alt="A finished search, step by step" width="520">

## What you need

- A **Mac or Windows** computer and an internet connection. No programming experience.
- Your **CV** (PDF or Word) and a **cover letter** (PDF, Word or text). The letter can describe
  the work you want in general.
- An **AI service**, which reads your documents and judges the jobs. Either a plan you already pay
  for, **ChatGPT** (Plus or Pro), **Claude** (Pro, Max or Ultra) or **Gemini** (a personal Google
  account or Google AI Plus, Pro or Ultra plan, through Antigravity CLI), which costs nothing
  extra, or a pay-per-use key, for example **Google Gemini** at about $1–2 for a one-day search.
- Optional: free keys for more job sites (**Adzuna**, **Reed**, **JSearch**) and a **Google Maps**
  key for public-transport travel times.

## Get started

1. **Download and start Jobcu.** On this page, click the green **Code** button, then **Download
   ZIP**. Unpack it and double-click **Start Jobcu.command** on a Mac, or **Start Jobcu.bat** on
   Windows, which shows it as **Start Jobcu** (the `.command` file is for Macs only). The first
   start installs what Jobcu needs and opens Jobcu in your browser.
   → [Install and start](docs/guides/install-and-start.md)

   ![On the first start, Jobcu asks for your AI and your two documents](docs/images/first-start.png)

2. **Connect your AI.** In **Settings → AI provider**, choose your plan or provider, save its key
   (a plan needs none), pick a model and click **Test connection**. **Use the recommended setup**
   chooses the best-value pay-per-use option in one click.
   → [Set up your keys](docs/guides/getting-your-keys.md)

   <img src="docs/images/settings-ai.png" alt="Choosing the AI provider and model in Settings" width="600">

3. **Add your documents and say where you want to work.** Write places and conditions in your
   own words, choose how recent the ads should be and which job types you want.
   → [How to use Jobcu](docs/guides/first-search.md)

   <img src="docs/images/search-form.png" alt="The search form, with a CV, a cover letter and a place" width="600">

4. **Click Find matching jobs.** A one-day search usually takes between half an hour and an hour;
   you can keep using your computer.

5. **Read your matches,** best first. **Open job** takes you to the ad; **Save** keeps a job,
   **Applied** records your application and **Not interested** hides it. Jobs still inside your next search window
   stay visible with a **Seen before** label.

## Write what you want in your own words

In **Where do you want to work?** you can write places and the kind of place you want:

- *Dublin or Cork.*
- *Germany, Ireland or the UK.*
- *Germany, within 50 minutes of a city centre by public transport.*
- *Anywhere in Europe, in a city with at least 0.3% of that country's population.*
- *A university town where more than 20% of the population are students.*

Jobcu shows how it understood each condition, which sources it used, and whether a result is an
estimate or couldn't be checked. A condition it couldn't check never removes a job. The
[usage guide](docs/guides/first-search.md#more-detailed-requests) has more examples, and **Edit**
corrects a misunderstanding for the jobs already found.

## Every score explained

Each job shows its score, the reasons, and the points for each part. When something needs your
attention, the card says so: a requirement your CV doesn't show, a language level above yours, or
a gap that limits the score.

![A job whose required data warehouse couldn't be confirmed from the CV](docs/images/job-checks.png)

![A job whose score is limited because its daily work differs from the person's](docs/images/job-limit.png)

## What it costs

Jobcu is free. The services you connect decide the rest:

| | Free | Cheap |
|---|---|---|
| **AI** | Your ChatGPT, Claude or Gemini plan; Gemini's free tier for a first try | Google Gemini pay-per-use: about $1–2 for a one-day search |
| **Job sites** | Most sources need no key; Adzuna, Reed and JSearch Free keys are free | JSearch Pay As You Go: about $0.30 for a one-day search |
| **Travel times** | Google Maps' 10,000 free route elements a month | $5 per 1,000 beyond them |

Free monthly allowances are shared equally over your searches: a 24-hour search gets one day's
share and a 72-hour search three, so the month never runs out early.
→ [What Jobcu costs, and how to keep it free](docs/guides/costs.md)

## Your privacy

- Your documents, keys, searches and results are stored only on your computer, in Jobcu's data
  folder, separate from the app.
- A search sends the text it needs to the AI service you chose, and search words to job sites.
  Jobcu never sends your CV to a job site, never logs in to one, and never applies for you.
- There is no Jobcu account and no telemetry. Optional connection recovery, which keeps a request
  at the AI provider for a short time, is off until you switch it on.

## Try it without keys

To see every page with made-up data, no keys and no requests to anyone, run the demo from a copy
of the source (it needs [uv](https://docs.astral.sh/uv/)):

```bash
uv run python tools/demo.py ~/jobcu-demo
```

It creates a made-up person, runs one search with a scripted AI and made-up job sites, and serves
Jobcu at `http://127.0.0.1:8799` until you stop it.

## Documentation

| Guide | What it covers |
|---|---|
| [Install and start](docs/guides/install-and-start.md) | Download, start, update and remove Jobcu |
| [Set up your keys](docs/guides/getting-your-keys.md) | Your AI (plan or key), job-site keys and Google Maps |
| [What Jobcu costs](docs/guides/costs.md) | Free and cheap options, and how free allowances are shared |
| [How to use Jobcu](docs/guides/first-search.md) | Your documents, your search, reading and keeping results |
| [Troubleshooting](docs/guides/troubleshooting.md) | What to do when something doesn't work |
| [Contributing](CONTRIBUTING.md) | Report a problem, suggest an idea, improve Jobcu |
| [Engineering](docs/ENGINEERING.md) · [Sources](docs/SOURCES.md) · [Roadmap](docs/ROADMAP.md) | How Jobcu is built, each job source's rules, and what comes next |

Jobcu is young and changes often; finished changes are in the pull requests.

## Contributing

Help is welcome: tell us about a problem, suggest an idea, add a job source or an AI provider, or
make a guide clearer. [CONTRIBUTING](CONTRIBUTING.md) explains how, and the demo above shows the
app without any keys.

## License and data credits

Jobcu is free and open source under the [MIT License](LICENSE): anyone may use, copy, change
and share it. © 2026 Utku Deniz Altiok.

The data below keeps its own licence:

Town, region, postcode and railway station data: © [GeoNames](https://www.geonames.org/),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
Belgian job offers: © Le Forem, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
School jobs in England contain public sector information licensed under the
[Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).
