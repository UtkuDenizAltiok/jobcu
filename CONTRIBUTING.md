# Contributing to Jobcu

Thank you for helping. Jobcu is a job-search app that runs on people's own computers, built in the
open under the [MIT License](LICENSE). Contributions are accepted under the same licence, and many
of them need no programming at all.

## Ways to help

- **Tell us about a problem.** Open an issue with **Something isn't working** and describe what
  happened, what you expected and how to make it happen again.
- **Suggest an idea or a job source.** Use **Idea or wish**, or **Suggest a job source** for a job
  site or an employer's career site Jobcu doesn't read yet.
- **Make a guide clearer.** The [guides](docs/guides) are written for people who don't program.
  If a step confused you, a better sentence or screenshot helps everyone after you.
- **Write code.** Fix a bug, add a job source or an AI provider, or take an item from the
  [roadmap](docs/ROADMAP.md).

**Everything on GitHub is public.** Use made-up examples in issues, code, tests and pull
requests: never your CV, cover letter, searches, results, keys, logs or screenshots of your own
data. The demo below makes made-up screenshots for you.

## See the app without keys

The demo fills a throwaway folder with a made-up person, runs one complete search with a scripted
AI and made-up job sites, and serves Jobcu on that folder. Nothing is sent to anyone and nothing
is paid:

```bash
uv run python tools/demo.py ~/jobcu-demo
```

Open `http://127.0.0.1:8799` to look at every page, and stop it with Ctrl+C. The screenshots in
the README and guides come from it.

## Set up a development copy

You need [Python 3.13](https://www.python.org/downloads/), [Git](https://git-scm.com/downloads)
and [uv](https://docs.astral.sh/uv/). From a terminal:

```bash
git clone https://github.com/UtkuDenizAltiok/jobcu.git
cd jobcu
uv sync --locked
git config core.hooksPath .githooks
uv run jobcu
```

`uv run jobcu` starts Jobcu as the start files do. While developing, keep your own data apart: set
`JOBCU_DATA_DIR` to an empty folder outside the checkout, for example
`JOBCU_DATA_DIR=~/jobcu-dev uv run jobcu`. `JOBCU_NO_BROWSER=1` starts it without opening the
browser. Jobcu is a Python (FastAPI) server with a plain HTML, CSS and JavaScript page: there is no
JavaScript build step.

## How Jobcu is organised

| Where | What |
|---|---|
| [`src/jobcu/`](src/jobcu) | The app: the search pipeline, places and travel, scoring, settings and the local server |
| [`src/jobcu/sources/`](src/jobcu/sources) | One adapter per job source, plus polite HTTP, budgets and the employer directory |
| [`src/jobcu/ai/`](src/jobcu/ai) | One adapter per AI provider; `client.py` is the only way Jobcu asks an AI anything |
| [`src/jobcu/web/`](src/jobcu/web) | The page: `index.html`, `app.js`, `style.css` |
| [`tests/`](tests) | Tests with made-up data, scripted AI providers and mocked HTTP |
| [`tools/`](tools) | Maintenance and measuring tools, and the demo |
| [`docs/`](docs) | [ENGINEERING](docs/ENGINEERING.md) (architecture and module map), [SOURCES](docs/SOURCES.md) (every source's rules), [ROADMAP](docs/ROADMAP.md), and the user [guides](docs/guides) |

AI coding agents start at [AGENTS.md](AGENTS.md): the product's rules and conventions on one page.

## Rules that are part of the product

These hold for every change; [AGENTS.md](AGENTS.md) has the full list.

- **Privacy.** Private data lives outside the checkout (`paths.ensure_data_dir()`), never in Git.
- **Respect every source.** Follow robots.txt, never get past a login, human check or block, and
  never imitate a browser to get past a refusal. A site whose terms forbid automated reading is
  read only for a person who switches it on for their own job search.
- **No automatic visits to application links,** which are often paid per click.
- **Keep a job unless its removal is certain.** Doubt is explained on the card, not decided away.
- **Every AI provider must work well.** Fix a provider's problem generically, never by tuning a
  prompt to one model; a model's claims need grounding in the ad or its own web sources.
- **Quality and coverage come first,** then cost, then speed. Never lower coverage silently.

## Checks before every commit

```bash
uv run ruff check .
uv run pytest -q
uv run python tools/check_no_secrets.py --all
git diff --check
```

The tests need no keys: they use made-up data, scripted AI providers and mocked HTTP, and each
test runs in its own throwaway data folder. Name a test as a sentence about behaviour, such as
`test_a_job_that_ten_sites_list_is_one_card`. `tests/test_docs.py` fails when a document links to
a missing file or section, or when ENGINEERING's module map misses a module or tool. Changes to
`app.js` also need a syntax check (`node --check src/jobcu/web/app.js`). GitHub runs everything
on macOS and Windows, with the privacy guard, for each pull request.

## Pull requests

- **One topic per pull request.** Say what changed, why, and the evidence: what you measured or
  tested, on which made-up data.
- **Update the docs in the same pull request:** the guides for anything a person sees, the module
  map in [ENGINEERING](docs/ENGINEERING.md) for a new module or tool, a source's record in
  [SOURCES](docs/SOURCES.md), and the [roadmap](docs/ROADMAP.md) when an item is done.
- **Database changes** are new entries at the end of `db.MIGRATIONS`.
- **Match the code around you:** comments explain why, in plain English; names say what things
  are; anything a person reads is short and plain.
- The repository merges with merge commits once the checks pass.

## Add a job source

1. **Check the site first.** Read its robots.txt and terms of use, and look for any history of
   legal action against automated readers. Sites with a real risk of legal action or lasting bans
   are never read. A site whose terms forbid automated reading, without such a risk, becomes an
   opt-in source with a note in `sources.TERMS_NOTES`.
2. **Write the adapter** in `src/jobcu/sources/`: a `JobSource` whose `search()` yields
   `FoundJob`s and whose `load_details()` reads a full ad when needed. Send every request through
   `PoliteClient` (`sources/http.py`), and use `sources/budget.py` for a source with limits.
3. **Register it** in `src/jobcu/sources/__init__.py`.
4. **Test it** with recorded, made-up responses and mocked HTTP: what it finds, the dates and
   places it reads, its failures and its limits.
5. **Record it** in [SOURCES](docs/SOURCES.md) (robots, terms, pace and what was measured) and in
   ENGINEERING's module map.

A new career-site system (an applicant tracking system many employers share) usually gives the
most jobs for the work; employers that use it can then be added to `src/jobcu/data/employers.json`
with `tools/check_employers.py`.

## Private data

Jobcu stores private data outside the checkout, in the platform's data folder unless
`JOBCU_DATA_DIR` is set: `~/Library/Application Support/Jobcu` on a Mac and the local
application-data folder on Windows. `paths.ensure_data_dir()` keeps it out of the repository. Keys,
settings, documents, saved searches, reviews, logs and captures must never be copied into Git or
any public place.

## Tools

The [tool index](docs/ENGINEERING.md#tools) describes the maintained tools. Some are read-only and
offline; others send requests to job sources or AI providers, which can cost money on your own
keys. Each tool's command-line help and code describe its options.
