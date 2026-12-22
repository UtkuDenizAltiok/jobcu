"""Jobcu's settings: everything the user chooses except API keys (see keystore.py).

Saved as settings.json in the data folder. A damaged file is set aside and
defaults are used, so Jobcu always starts.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from jobcu.paths import ensure_data_dir

SETTINGS_FILENAME = "settings.json"

ProviderId = Literal["anthropic", "chatgpt", "claude", "gemini", "gemini_plan", "openai",
                     "openrouter", "mimo", "openai_compatible"]
# Providers that run on the person's own subscription plan, not a paid API key ("My AI plans",
# the owner's choice, 2026-12-02): they cost no money, so no price, spending limit or free
# allowance applies to them, and every AI step stays on the plan, online research included.
# "chatgpt" signs in with ChatGPT; "claude" runs the person's own Claude Code; "gemini_plan"
# runs the person's own Antigravity CLI (`agy`).
PLAN_PROVIDERS = frozenset({"chatgpt", "claude", "gemini_plan"})
Effort = Literal["minimal", "low", "medium", "high"]
CompatibleProtocol = Literal["chat_completions", "responses", "messages"]
CompatibleReasoning = Literal["effort", "thinking", "provider_default"]
CompatibleMedium = Literal["medium", "high", "max"]
ResearchProviderId = Literal["anthropic", "gemini", "openai", "mimo"]


class AISettings(BaseModel):
    provider: ProviderId | None = None
    model: str = ""
    # Optional second model for the few reasoning-heavy steps (reading the CV and
    # cover letter, understanding the location text). Empty means "use `model`".
    reasoning_model: str = ""
    # Only for custom "Other" providers.
    base_url: str = ""
    compatible_protocol: CompatibleProtocol = "chat_completions"
    compatible_reasoning: CompatibleReasoning = "effort"
    # Explicit native mapping for hosts without a literal medium. Never map to low/off.
    compatible_medium: CompatibleMedium = "medium"
    # Optional independent provider for cited online research only. Structured extraction,
    # including extraction after research, continues to use the main configuration.
    research_provider: ResearchProviderId | None = None
    research_model: str = ""
    # Explicit privacy choice: supported providers can retain one operation for reconnecting.
    recover_interrupted_requests: bool = False
    # Google's Flex processing: the same model at half the token price, queued for minutes
    # when Google is busy. While Google refuses Flex, structured requests go through its Batch
    # API (also half price; needs request recovery), web look-ups at the normal price.
    flex_processing: bool = False
    # Reasoning effort per kind of step: medium everywhere, the owner's choice (2026-09-24).
    # `scoring_effort` is for the many small steps (quick check, scoring), `reasoning_effort` for
    # reading documents and places, writing the search words and for web look-ups. Custom
    # controls are explicit and rejected controls stop; legacy native compatibility is handled
    # in ai/client.py.
    scoring_effort: Effort | None = "medium"
    reasoning_effort: Effort | None = "medium"

    @model_validator(mode="after")
    def _plan_does_everything(self):
        # Never part of the work on a plan and part on a paid key: research uses the plan too.
        if self.provider in PLAN_PROVIDERS:
            self.research_provider = None
            self.research_model = ""
        return self

    @model_validator(mode="before")
    @classmethod
    def _preserve_legacy_compatible(cls, data):
        # Older custom APIs were never sent effort. Preserve that explicit legacy behavior
        # rather than break a saved service; new configurations ask for effort by default.
        if isinstance(data, dict) and data.get("provider") == "openai_compatible" and (
                "compatible_reasoning" not in data and "compatible_protocol" not in data):
            return {**data, "compatible_reasoning": "provider_default"}
        return data


class LimitSettings(BaseModel):
    # Searches finish without arbitrary scoring/research pauses by default. A person can set
    # an optional cap; Jobcu then asks before continuing and never skips silently.
    scoring_cap: int | None = Field(default=None, ge=1)
    # AI web look-ups in one search, for place conditions and vacancy requirements.
    web_search_cap: int | None = Field(default=None, ge=0)
    # The research provider's free web searches a month (Google: 5,000 for Gemini 3 and newer,
    # in Pacific time). Each search gets a fair share of what is left this month; Jobcu asks
    # before using more, so free searches are never silently followed by paid ones.
    free_web_searches: int | None = Field(default=None, ge=0)
    # The searches the person plans a month. Free monthly allowances (JSearch, Adzuna, the free
    # web searches above) are shared equally over them; empty: the last two weeks' habit.
    searches_per_month: int | None = Field(default=None, ge=1, le=300)
    # Optional monthly limits. AI work stops when one is reached.
    monthly_token_limit: int | None = Field(default=None, ge=1)
    monthly_cost_limit: float | None = Field(default=None, gt=0)
    # Local cap on Google Maps route-matrix elements, including sampled destinations.
    # Billing allowances depend on Google's current terms; this is not a guarantee of free use.
    maps_monthly_routes: int = Field(default=9000, ge=0)
    # Days a travel time Google Maps measured is used again for exactly the same place and
    # destination instead of asking again (0: never). Google's Routes terms allow keeping only
    # coordinates, so this is the person's own choice (the owner's: 90 days, 2026-10-30).
    maps_memory_days: int = Field(default=0, ge=0, le=365)
    # What a reached limit on something paid does: "stop" that work (the default), or only "tell"
    # in the search's notes and go on (the owner's choice, 2026-10-30: they keep their own
    # spending controls at the providers). Covers the monthly AI token and cost limits, the free
    # web searches and the Google Maps route limit. Free-only allowances (Adzuna, JSearch) always
    # stop, and the per-search caps above stay caps.
    paid_limits: Literal["stop", "tell"] = "stop"


class ModelPrice(BaseModel):
    """What a model costs, entered by the user, so Jobcu can estimate money spent."""

    provider: ProviderId
    model: str
    input_per_million: float = Field(ge=0)
    output_per_million: float = Field(ge=0)
    cached_input_per_million: float | None = Field(default=None, ge=0)
    web_search_per_thousand: float | None = Field(default=None, ge=0)
    currency: str = "USD"


class CSVCalculation(BaseModel):
    """An explicitly reviewed integer aggregation, with raw rows retained for verification."""

    model_config = {"extra": "forbid"}
    group_by: list[str] = Field(min_length=1)
    sum_columns: list[str] = Field(min_length=1)
    row_identity: list[str] = []  # individual identities when any grouping value is blank
    separate_values: dict[str, list[str]] = {}  # reviewed collective/non-entity group labels

    @model_validator(mode="after")
    def distinct_columns(self):
        columns = [*self.group_by, *self.sum_columns, *self.row_identity]
        if len(set(columns)) != len(columns) or any(not name.strip() for name in columns):
            raise ValueError("Calculation columns must be distinct and nonblank")
        if any(name not in self.group_by or not values
               for name, values in self.separate_values.items()):
            raise ValueError("Separate values must name a grouping column and exact labels")
        return self


class EvidenceCSV(BaseModel):
    """Reviewed exact rows/columns of a fresh complete public CSV, never a verdict."""

    model_config = {"extra": "forbid"}

    delimiter: Literal[",", ";", "\t"] = ","
    columns: list[str] = Field(min_length=1)
    equals: dict[str, list[str]] = {}  # AND across columns, OR within each exact value list
    calculation: CSVCalculation | None = None

    @model_validator(mode="after")
    def valid_selection(self):
        if len(set(self.columns)) != len(self.columns) or any(
                not name.strip() for name in self.columns):
            raise ValueError("CSV columns must have unique nonblank names")
        if any(not name.strip() or not values for name, values in self.equals.items()):
            raise ValueError("CSV row filters need a named column and at least one exact value")
        return self


class PlaceEvidencePage(BaseModel):
    """Selected public references, not cached facts or provider answers."""

    url: str
    title: str
    country: str
    towns: list[str] = []  # empty: country context, insufficient as this city's own evidence
    pages: list[int] = []  # optional one-based PDF pages; never silently truncate a document
    pages_by_town: dict[str, list[int]] = {}  # whole table pages, not remembered place verdicts
    aliases_by_town: dict[str, list[str]] = {}  # reviewed names appearing in a shared table
    required_labels_by_town: dict[str, str] = {}  # exact reviewed geographic unit in the source
    must_cite_for_towns: list[str] = []  # reviewed dependencies for this condition's comparison
    csv_selection: EvidenceCSV | None = None  # explicit source scope, not inferred city keywords
    permission: str  # dated source/permission review, retained privately with the selection


class EvidenceLink(BaseModel):
    url: str
    title: str = ""


class CountryDecision(BaseModel):
    """A reviewed answer for every city of one country, given with its reason and sources, so
    no city there is looked up one by one (Ireland for the owner's far-right rule: no party
    PopuList 4.0 classifies as far right, about 1.3% for the small ones in 2024)."""

    country: str
    meets: bool
    reason: str
    sources: list[EvidenceLink]
    reviewed: str  # who decided it and when, from which review


class PlaceEvidenceSet(BaseModel):
    fact_key: str  # exact interpreted question's SHA-256; not a fuzzy political/keyword rule
    # The whole request the set was reviewed for (reference_sources.request_key). While that
    # request is unchanged and holds this one looked-up reference fact, the set still applies
    # when another provider or a fresh reading words or splits the fact differently.
    request_key: str | None = None
    # The reviewed question in words. A reworded request whose one looked-up fact asks the same
    # (reference_sources.same_question_sets, asked once per wording) uses the set too; a set
    # without it applies only to its exact fact or request.
    fact_text: str = ""
    sources: list[PlaceEvidencePage]
    country_decisions: list[CountryDecision] = []


JobType = Literal[
    "full_time_permanent",
    "fixed_term",
    "part_time",
    "internship_or_working_student",
    "freelance_or_contract",
]
JOB_TYPES: tuple[str, ...] = JobType.__args__  # type: ignore[attr-defined]


class SearchForm(BaseModel):
    """What the user filled in on the search screen, kept for their next visit."""

    location_text: str = Field(default="", max_length=2000)
    # What the documents don't say, such as citizenship or a newer language level (profile.py).
    about_you: str = Field(default="", max_length=500)
    posted_within_hours: Literal[6, 24, 48, 72, 168] = 24
    job_types: list[JobType] = list(JOB_TYPES)
    exclude_remote: bool = False


# Settings files from before version 2 hold "low" for scoring, the old default nobody could change
# on screen; the owner then chose medium everywhere (docs/ENGINEERING.md, 2026-09-24).
SETTINGS_VERSION = 2


class Settings(BaseModel):
    version: int = SETTINGS_VERSION
    ai: AISettings = AISettings()
    search_form: SearchForm = SearchForm()
    limits: LimitSettings = LimitSettings()
    prices: list[ModelPrice] = []
    use_web_search: bool = True
    # Established sources are on unless switched off here; new opt-ins are separate below.
    sources_disabled: list[str] = []
    # New sources with a separate account/budget need a positive choice, including on upgrade.
    source_opt_ins: list[str] = []
    place_evidence: list[PlaceEvidenceSet] = []

    @model_validator(mode="before")
    @classmethod
    def _upgrade(cls, data):
        if isinstance(data, dict) and data.get("version", 1) < SETTINGS_VERSION:
            ai = data.get("ai")
            if isinstance(ai, dict) and ai.get("scoring_effort") == "low":
                data = {**data, "ai": {**ai, "scoring_effort": "medium"}}
            data = {**data, "version": SETTINGS_VERSION}
        return data


def settings_path(folder: Path | None = None) -> Path:
    return (folder if folder is not None else ensure_data_dir()) / SETTINGS_FILENAME


def load_settings(folder: Path | None = None) -> Settings:
    path = settings_path(folder)
    try:
        return Settings.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError, ValidationError):
        os.replace(path, path.with_name(SETTINGS_FILENAME + ".damaged"))
        return Settings()


def save_settings(settings: Settings, folder: Path | None = None) -> None:
    path = settings_path(folder)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".settings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            json.dump(settings.model_dump(mode="json"), tmp, indent=2)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
