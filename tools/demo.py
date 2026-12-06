"""A demo Jobcu filled with made-up data: every page to look at, the buttons to try, and the
screenshots in the documentation, with nobody's documents or keys and no request to anyone.

    uv run python tools/demo.py DEMO_FOLDER [--port 8799] [--no-serve]

DEMO_FOLDER must be a new or empty folder, or one this tool made before (it starts afresh),
outside the Jobcu checkout. The tool saves a made-up person's CV and cover letter there, a
place text and settings, then runs one complete search inside Jobcu: a scripted AI stands in
for the AI provider and made-up job sites stand in for the real ones, so no AI provider, job
site or map service is contacted and nothing is paid. It then serves Jobcu on that folder at
http://127.0.0.1:PORT until you stop it (Ctrl+C). The saved key is a placeholder that works
nowhere: to search for real, use your own Jobcu, not this folder.
"""

import argparse
import io
import json
import os
import re
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

MARKER = "demo-folder.txt"
PLACEHOLDER_KEY = "demo-key-that-works-nowhere-0000"

CV = """Sam Taylor
Data Analyst · Hamburg, Germany · sam.taylor@example.com
Profile: Data analyst with four years of experience turning sales and operations data into
dashboards, forecasts and clear recommendations.
Experience
2022-2026 Data Analyst, Harbourline Retail GmbH, Hamburg: Power BI dashboards for 40 stores,
SQL models in dbt, weekly demand forecasts in Python, A/B tests for the online shop.
2021-2022 Working student in business intelligence, Elbtal Logistics, Hamburg: Excel and SQL
reports for the warehouse team.
Education
MSc Business Analytics, University of Hamburg, 2022
BSc Economics, University of Valencia, 2020
Skills: SQL, Python (pandas, scikit-learn), Power BI, dbt, Excel, A/B testing, forecasting,
presenting results to managers.
Languages: Spanish (native), English (C1), German (B2)."""

LETTER = """I am looking for a data analyst or business intelligence role where analysis changes
decisions: a team that values clean data models, honest dashboards and good questions. I would
like hybrid work in Hamburg or Berlin, and I can work in English and German."""

PLACE_TEXT = "Hamburg or Berlin"

PROFILE = {
    "summary": "Data analyst with four years of experience turning sales and operations data "
               "into dashboards, forecasts and clear recommendations.",
    "current_or_last_role": "Data Analyst",
    "field": "Data analysis and business intelligence",
    "skills": ["SQL", "Python", "Power BI", "dbt", "Excel", "A/B testing", "Forecasting"],
    "technical_areas": ["Business intelligence", "Demand forecasting", "Data visualisation"],
    "years_full_time_experience": 4,
    "years_student_or_part_time_experience": 1,
    "experience_note": "Four years full time as a data analyst (2022-2026) and one year as a "
                       "working student (2021-2022).",
    "seniority": "mid",
    "education": [
        {"degree": "MSc Business Analytics", "institution": "University of Hamburg",
         "finished": "2022"},
        {"degree": "BSc Economics", "institution": "University of Valencia", "finished": "2020"},
    ],
    "languages": [
        {"language": "Spanish", "level_as_written": "native", "cefr": "native",
         "cefr_is_estimate": False},
        {"language": "English", "level_as_written": "C1", "cefr": "C1",
         "cefr_is_estimate": False},
        {"language": "German", "level_as_written": "B2", "cefr": "B2",
         "cefr_is_estimate": False},
    ],
    "target_roles": ["Data Analyst", "BI Analyst", "Analytics Engineer"],
    "target_fields": ["Data analysis", "Business intelligence"],
    "preferences": ["Hybrid work", "A team that values clean data models"],
    "work_mode_preference": "hybrid",
    "dealbreakers": [],
    "work_authorisation": None,
    "work_rights": [{"country": "DE", "now": "yes", "later": "yes",
                     "basis": "EU citizen (Spanish degree, lives in Hamburg)"}],
    "free_movement_in_eu_eea": True,
    "ignored_as_application_specific": [],
}

LOCATION = {
    "understood_as": "Jobs in Hamburg or Berlin.",
    "limits_countries": True,
    "countries": ["DE"],
    "places": [
        {"name": "Hamburg", "local_name": "Hamburg", "country": "DE", "kind": "city",
         "radius_km": None, "languages": ["de"]},
        {"name": "Berlin", "local_name": "Berlin", "country": "DE", "kind": "city",
         "radius_km": None, "languages": ["de"]},
    ],
    "conditions_about_places": [],
    "conditions_about_the_job": [],
    "outside_supported_area": [],
}

WORDS = {"terms": [
    {"text": "Data Analyst", "language": "en", "kind": "job_title"},
    {"text": "BI Analyst", "language": "en", "kind": "job_title"},
    {"text": "Analytics Engineer", "language": "en", "kind": "job_title"},
    {"text": "Datenanalyst", "language": "de", "kind": "job_title"},
    {"text": "Power BI", "language": "en", "kind": "field_or_skill"},
    {"text": "SQL", "language": "en", "kind": "field_or_skill"},
]}

# The made-up job sites' ads: (site, hours ago, title, company, town, job type, work mode, text,
# and how the scripted AI scores the ad, or None for titles its first look drops).
ADS = [
    ("board", 3, "Data Analyst (m/w/d) – Sales & Operations", "Nordlicht Energie GmbH",
     "Hamburg", "full_time_permanent", "hybrid",
     "Nordlicht Energie supplies green electricity to 300,000 homes. Your tasks: build and run "
     "Power BI dashboards for sales and operations, model data in SQL, and forecast demand. "
     "Your profile: at least 3 years of experience as a data analyst; very good SQL and Power "
     "BI skills; Python is a plus; good German and English. We offer hybrid work (two office "
     "days in Hamburg), 30 days of holiday and a training budget.",
     {"role": 37, "seniority": 18, "hard": 14, "place": 9,
      "languages": [("German", "B2", True), ("English", "B2", True)],
      "years": 3, "years_words": "at least 3 years of experience as a data analyst",
      "checks": [("SQL and Power BI", "very good SQL and Power BI skills", "Power BI",
                  "met")],
      "reasons": ["Same work as your current role: Power BI dashboards, SQL and forecasting",
                  "Your four years match the three asked", "Hybrid in Hamburg, as you want"]}),
    ("careers", 5, "BI Analyst (Power BI)", "Spreeblick Mobility GmbH", "Berlin",
     "full_time_permanent", "hybrid",
     "Spreeblick runs e-scooter and bike sharing in four cities. As BI Analyst you own our "
     "Power BI reporting, write SQL against our warehouse and help teams answer questions with "
     "data. You bring 2+ years of experience with Power BI and SQL and fluent English; German "
     "is a plus. Hybrid work from our Berlin office.",
     {"role": 34, "seniority": 17, "hard": 13, "place": 8,
      "languages": [("English", "C1", True), ("German", "B1", False)],
      "years": 2, "years_words": "2+ years of experience with Power BI and SQL",
      "checks": [("Power BI and SQL", "2+ years of experience with Power BI and SQL", "SQL",
                  "met")],
      "reasons": ["Power BI reporting and SQL are your main skills",
                  "English is enough here", "Berlin, hybrid"]}),
    ("careers", 8, "Analytics Engineer – dbt & SQL", "Isarwerk Software GmbH", "Berlin",
     "full_time_permanent", "hybrid",
     "Isarwerk builds planning software for manufacturers. As Analytics Engineer you model our "
     "product data with dbt and SQL and make it reliable for analysts. Required: experience "
     "with dbt; strong SQL; experience with a cloud data warehouse (Snowflake or BigQuery). "
     "Nice to have: Python. English is our working language.",
     {"role": 31, "seniority": 17, "hard": 10, "place": 8,
      "languages": [("English", "B2", True)],
      "years": None, "years_words": "",
      "checks": [("dbt", "experience with dbt", "dbt", "met"),
                 ("Cloud data warehouse", "experience with a cloud data warehouse "
                  "(Snowflake or BigQuery)", "", "unclear")],
      "reasons": ["dbt and SQL modelling you already do",
                  "Your CV doesn't say which data warehouse you used"]}),
    ("board", 6, "Junior Data Analyst", "Elbe Logistics Group", "Hamburg",
     "full_time_permanent", "on_site",
     "Elbe Logistics plans transport for retailers across northern Germany. As Junior Data "
     "Analyst you prepare Excel and SQL reports for the planning team and learn Power BI. "
     "Good German is needed for daily work with drivers and warehouses. On site in Hamburg.",
     {"role": 31, "seniority": 9, "hard": 14, "place": 6,
      "languages": [("German", "B2", True)],
      "years": None, "years_words": "",
      "checks": [],
      "reasons": ["The work fits, but it is a junior role below your four years",
                  "On site, not hybrid"]}),
    ("public", 11, "Datenanalyst (w/m/d) Controlling", "Alstertor Handel AG", "Hamburg",
     "full_time_permanent", "hybrid",
     "Alstertor Handel betreibt 60 Fachmärkte in Norddeutschland. Ihre Aufgaben: Analysen und "
     "Berichte für das Controlling mit SQL und Power BI. Ihr Profil: abgeschlossenes Studium, "
     "mehrjährige Erfahrung in der Datenanalyse, verhandlungssichere Deutschkenntnisse (C1). "
     "Hybrides Arbeiten möglich.",
     {"role": 33, "seniority": 17, "hard": 13, "place": 8,
      "languages": [("German", "C1", True)],
      "years": None, "years_words": "",
      "checks": [],
      "reasons": ["Analysis and reporting with SQL and Power BI",
                  "Asks for German at C1; your CV says B2"]}),
    ("board", 14, "Marketing Data Analyst (GA4)", "Kiezfunk Media", "Berlin",
     "full_time_permanent", "hybrid",
     "Kiezfunk Media runs local news sites. You analyse reader journeys in Google Analytics 4, "
     "run A/B tests on our pages and present results to editors. Experience with Google "
     "Analytics 4 is required; SQL is a plus. English or German.",
     {"role": 25, "seniority": 16, "hard": 9, "place": 8,
      "languages": [("English", "B2", False), ("German", "B2", False)],
      "years": None, "years_words": "",
      "checks": [("Google Analytics 4", "Experience with Google Analytics 4 is required", "",
                  "unclear")],
      "reasons": ["A/B testing you have done", "Marketing analytics is new for you"]}),
    ("careers", 20, "Senior Data Scientist, Forecasting", "Brandenburger Health Tech",
     "Berlin", "full_time_permanent", "remote",
     "Lead our forecasting models for hospital staffing. You have 7+ years of experience in "
     "data science, deep knowledge of time-series models and a PhD in statistics or a related "
     "field. Fully remote within Germany.",
     {"role": 27, "seniority": 6, "hard": 7, "place": 7,
      "languages": [("English", "C1", True)],
      "years": 7, "years_words": "7+ years of experience in data science",
      "checks": [("Time-series modelling", "deep knowledge of time-series models",
                  "Forecasting", "unclear")],
      "reasons": ["Forecasting is part of your work", "Asks for 7 years; you have 4",
                  "A senior research role"]}),
    ("public", 9, "Sales Manager DACH", "Hanse Software", "Hamburg", "full_time_permanent",
     "hybrid", "Grow our customer base in Germany, Austria and Switzerland.", None),
    ("public", 7, "Registered Nurse (ICU)", "Spree Hospital", "Berlin", "full_time_permanent",
     "on_site", "Intensive care nursing, three shifts.", None),
]
# The same advertisement on a second site: one card with both links.
COPIES = [("careers", 0)]
SITES = {"board": "Example Job Board", "careers": "Example employer careers",
         "public": "Example public jobs"}


def use_folder(folder: Path) -> None:
    """Point Jobcu at the demo folder before any of it is loaded: never the real data folder."""
    resolved = folder.resolve()
    if ROOT in (resolved, *resolved.parents):
        sys.exit("Choose a demo folder outside the Jobcu checkout.")
    if (resolved / MARKER).exists():
        shutil.rmtree(resolved)  # an earlier demo: start afresh, or its jobs count as seen
    resolved.mkdir(parents=True, exist_ok=True)
    if any(resolved.iterdir()):
        sys.exit(f"{resolved} isn't empty. Choose a new or empty folder for the demo.")
    os.environ["JOBCU_DATA_DIR"] = str(resolved)
    (resolved / MARKER).write_text("A demo Jobcu made by tools/demo.py: made-up data only.\n",
                                   encoding="utf-8")


def prepare() -> None:
    import docx

    from jobcu import documents
    from jobcu.keystore import KeyStore
    from jobcu.settings import AISettings, Settings, save_settings

    document = docx.Document()
    for line in CV.splitlines():
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    documents.save_upload("cv", "Sam Taylor CV.docx", buffer.getvalue())
    documents.save_upload("cover_letter", "Cover letter.txt", LETTER.encode("utf-8"))
    settings = Settings()
    settings.ai = AISettings(provider="gemini", model="gemini-3.8-flash",
                             flex_processing=True, recover_interrupted_requests=True,
                             scoring_effort="low", reasoning_effort="medium")
    settings.search_form.location_text = PLACE_TEXT
    settings.search_form.job_types = ["full_time_permanent", "fixed_term"]
    # Google's free web searches a month, shared over a search a day (see the guides).
    settings.limits.free_web_searches = 5000
    settings.limits.searches_per_month = 30
    save_settings(settings)
    KeyStore().set("ai_gemini", PLACEHOLDER_KEY)


def scripted_ai():
    from jobcu.ai.base import ProviderAdapter, RawReply, Usage

    class ScriptedAI(ProviderAdapter):
        """Answers like a careful AI would for the made-up person and ads."""

        def __init__(self):
            super().__init__("")

        def complete_json(self, *, schema_name, prompt, **request):
            if schema_name == "_ConnectionProbe":
                answer = {"ok": True, "word": "jobcu"}  # Settings' test, in the demo
            elif schema_name == "QuickPassAnswer":
                dropped = [ad[2] for ad in ADS if ad[8] is None]
                ids = [found for line in prompt.splitlines()
                       if (found := re.match(r"(J\d+) \| (.+?)(?: \||$)", line))
                       and any(found[2].startswith(title) for title in dropped)]
                answer = {"clearly_unrelated": [found[1] for found in ids], "places": []}
            elif schema_name == "ScoringAnswer":
                answer = {"scores": [score(job_id, block) for job_id, block in
                                     re.findall(r"^JOB (J\d+)(.*?)(?=^JOB J\d+|\Z)", prompt,
                                                re.MULTILINE | re.DOTALL)]}
            elif schema_name in ("Profile", "LocationInterpretation", "SearchWordsAnswer"):
                answer = {"Profile": PROFILE, "LocationInterpretation": LOCATION,
                          "SearchWordsAnswer": WORDS}[schema_name]
            else:
                raise RuntimeError(f"The demo's AI has no answer for {schema_name}")
            # Made-up usage, about what a real request of this kind uses.
            return RawReply(json.dumps(answer), Usage(len(prompt) // 4, 600))

        def list_models(self):
            return ["gemini-3.8-flash"]

    return ScriptedAI()


def score(job_id: str, block: str) -> dict:
    ad = next(ad for ad in ADS if ad[3] in block)  # companies are unique
    plan = ad[8]
    return {
        "job_id": job_id, "ad_language": "German" if "Ihre Aufgaben" in ad[7] else "English",
        "languages_asked": [{"language": language, "level": level, "must_have": must}
                            for language, level, must in plan["languages"]],
        "years_required": plan["years"], "years_words": plan["years_words"],
        "doctorate": "not_required", "citizenship_or_clearance": "no_such_requirement",
        "citizenship_or_clearance_words": "",
        "requirement_checks": [{"requirement": name, "ad_words": ad_words,
                                "profile_words": profile_words, "status": status,
                                "central_to_role": status == "met"}
                               for name, ad_words, profile_words, status in plan["checks"]],
        "role_and_skills": plan["role"], "seniority": plan["seniority"],
        "hard_requirements": plan["hard"], "location_and_preferences": plan["place"],
        "reasons": plan["reasons"], "job_type": ad[5], "work_mode": ad[6],
        "fully_remote": ad[6] == "remote",
    }


def made_up_sources():
    from jobcu.sources.base import FoundJob, JobSource

    class MadeUpSite(JobSource):
        kind = "job_board"

        def __init__(self, site: str):
            self.id, self.name = f"demo_{site}", SITES[site]
            self.site = site

        def search(self, query, ctx):
            now = datetime.now(UTC)
            ads = [(number, ad) for number, ad in enumerate(ADS) if ad[0] == self.site]
            ads += [(number, ADS[number]) for site, number in COPIES if site == self.site]
            for number, (_, hours, title, company, town, job_type, mode, text, _) in ads:
                ctx.report.requests += 1
                yield FoundJob(
                    source=self.id, source_job_id=f"{self.site}-{number}",
                    url=f"https://{self.site}.jobs.example.com/{number}", title=title,
                    company=company, location_text=town, country="DE",
                    posted_at=now - timedelta(hours=hours, minutes=7 * number),
                    date_precision="exact", description=text, description_is_complete=True,
                    job_types=[job_type], work_mode=mode)

        def load_details(self, job, ctx):
            return job

    return [MadeUpSite(site) for site in SITES]


def no_requests():
    """Nothing in the demo may reach the internet: any request fails at once."""
    import httpx
    import httpx2

    def refuse(self, request, *args, **kwargs):
        raise httpx.ConnectError(f"The demo makes no requests ({request.url.host})")

    httpx.Client.send = refuse
    httpx2.Client.send = refuse


def run_search() -> dict:
    from jobcu import pipeline, search
    from jobcu.ai import client
    from jobcu.settings import load_settings

    no_requests()
    client.AIClient.adapter = lambda self: scripted_ai()
    pipeline.all_sources = made_up_sources

    def employers_found(run, *args, **kwargs):
        # Finding employers needs the AI's web search; the scripted AI has none, so the step
        # says what a real one says (the made-up job sites stand in for their job lists).
        run.update("employers", "done", "Your AI named 6 employers: 2 more job lists Jobcu "
                                        "can read, 4 read already")

    search._find_employers = employers_found
    manager = search.SearchManager()
    manager.start(load_settings().search_form)
    deadline = time.monotonic() + 300
    while manager.current.status == "running" and time.monotonic() < deadline:
        time.sleep(0.2)
    return manager.current.snapshot()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--port", type=int, default=8799)
    parser.add_argument("--no-serve", action="store_true",
                        help="make the demo folder and stop, without serving it")
    options = parser.parse_args()
    use_folder(options.folder)
    prepare()
    result = run_search()
    jobs = result.get("result", {}).get("jobs", {})
    print(f"Demo search {result['status']}: {len(jobs.get('cards', []))} cards"
          + (f" ({result['error']})" if result.get("error") else ""))
    if options.no_serve:
        return 0 if result["status"] == "finished" else 1
    import uvicorn

    from jobcu.app import create_app

    print(f"Demo Jobcu: http://127.0.0.1:{options.port}/  (stop with Ctrl+C)")
    uvicorn.run(create_app(), host="127.0.0.1", port=options.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
