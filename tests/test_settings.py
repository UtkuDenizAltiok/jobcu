import json

import pytest
from pydantic import ValidationError

from jobcu.settings import (
    AISettings,
    CSVCalculation,
    EvidenceCSV,
    PlaceEvidencePage,
    PlaceEvidenceSet,
    Settings,
    load_settings,
    save_settings,
    settings_path,
)


def test_defaults_when_nothing_saved():
    settings = load_settings()
    assert settings.ai.provider is None
    assert settings.limits.scoring_cap is None
    assert settings.limits.web_search_cap is None
    assert settings.search_form.posted_within_hours == 24
    assert settings.ai.compatible_reasoning == "effort"
    assert settings.ai.compatible_medium == "medium"
    assert settings.ai.research_provider is None
    assert settings.ai.recover_interrupted_requests is False


def test_legacy_custom_api_keeps_its_unsent_effort_without_changing_medium_default():
    ai = AISettings.model_validate({"provider": "openai_compatible", "model": "old-model"})
    assert ai.compatible_protocol == "chat_completions"
    assert ai.compatible_reasoning == "provider_default"
    assert ai.scoring_effort == ai.reasoning_effort == "medium"
    new = AISettings(provider="openai_compatible", compatible_protocol="responses")
    assert new.compatible_reasoning == "effort"


def test_saved_settings_come_back():
    settings = Settings()
    settings.ai.provider = "gemini"
    settings.ai.model = "some-model"
    settings.search_form.posted_within_hours = 72
    settings.limits.scoring_cap = 100
    settings.limits.web_search_cap = 20
    settings.limits.monthly_token_limit = 100000
    settings.limits.monthly_cost_limit = 25
    settings.limits.maps_monthly_routes = 1000
    save_settings(settings)
    assert load_settings().ai.model == "some-model"
    assert load_settings().search_form.posted_within_hours == 72
    assert load_settings().limits == settings.limits


def test_damaged_settings_file_is_set_aside():
    path = settings_path()
    path.write_text("{broken", encoding="utf-8")
    assert load_settings() == Settings()
    assert path.with_name(path.name + ".damaged").exists()


def test_reviewed_csv_selection_roundtrips_without_changing_legacy_references():
    legacy = dict(url="https://fictional.example.test/table", title="Fictional services",
                  country="DE", towns=["Springford"], permission="Fictional reuse permission")
    assert PlaceEvidencePage(**legacy).csv_selection is None
    selected = PlaceEvidencePage(**legacy, csv_selection={"delimiter": ";",
        "columns": ["Town", "Service"], "equals": {"Region": ["Fictional city"]}},
        must_cite_for_towns=["Springford"])
    settings = Settings(place_evidence=[PlaceEvidenceSet(fact_key="fictional", sources=[selected])])
    save_settings(settings)
    assert load_settings().place_evidence == settings.place_evidence


@pytest.mark.parametrize("selection", [
    {"columns": []}, {"columns": ["Town", "Town"]}, {"columns": [" "]},
    {"columns": ["Town"], "equals": {"Region": []}},
    {"columns": ["Town"], "equals": {" ": ["City"]}},
    {"columns": ["Town"], "delimiter": "|"},
    {"columns": ["Town"], "equal": {"Region": ["City"]}},
])
def test_invalid_reviewed_csv_scope_is_rejected(selection):
    with pytest.raises(ValidationError):
        EvidenceCSV.model_validate(selection)


def test_calculation_scope_roundtrips_as_selection_metadata_without_a_saved_verdict():
    selection = EvidenceCSV(columns=["City", "Group", "Count", "Member"], calculation={
        "group_by": ["Group"], "sum_columns": ["Count"], "row_identity": ["Member"]})
    assert EvidenceCSV.model_validate_json(selection.model_dump_json()) == selection


@pytest.mark.parametrize("spec", [
    {"group_by": [], "sum_columns": ["Count"]},
    {"group_by": ["Group"], "sum_columns": []},
    {"group_by": ["Group"], "sum_columns": ["Group"]},
    {"group_by": ["Group"], "sum_columns": ["Count"], "row_identity": ["Group"]},
    {"group_by": [" "], "sum_columns": ["Count"]},
    {"group_by": ["Group"], "sum_columns": ["Count"], "sums": ["Count"]},
    {"group_by": ["Group"], "sum_columns": ["Count"], "separate_values": {"Other": ["A"]}},
    {"group_by": ["Group"], "sum_columns": ["Count"], "separate_values": {"Group": []}},
])
def test_invalid_or_ambiguous_calculation_metadata_is_rejected(spec):
    with pytest.raises(ValidationError):
        CSVCalculation.model_validate(spec)


def test_older_settings_move_from_low_to_medium_thinking_once(temporary_data_dir):
    # The owner's choice (2026-09-24): medium everywhere. "low" was the old default nobody
    # could change on screen.
    old = {"ai": {"provider": "gemini", "model": "m", "scoring_effort": "low",
                  "reasoning_effort": "medium"}}
    temporary_data_dir.mkdir(parents=True, exist_ok=True)
    settings_path().write_text(json.dumps(old), encoding="utf-8")
    settings = load_settings()
    assert settings.ai.scoring_effort == "medium" and settings.version == 2
    # From version 2 on, what is saved stays as saved.
    settings.ai.scoring_effort = "low"
    save_settings(settings)
    assert load_settings().ai.scoring_effort == "low"
    assert Settings().ai.scoring_effort == "medium"


def test_the_48_hour_window_is_accepted_saved_and_kept_in_step_with_the_page():
    import re
    from pathlib import Path
    from typing import get_args

    from jobcu.settings import SearchForm

    allowed = list(get_args(SearchForm.model_fields["posted_within_hours"].annotation))
    assert allowed == [6, 24, 48, 72, 168]

    settings = Settings()
    settings.search_form.posted_within_hours = 48
    save_settings(settings)
    assert load_settings().search_form.posted_within_hours == 48

    with pytest.raises(ValidationError):
        SearchForm(posted_within_hours=36)  # type: ignore[arg-type]

    web = Path(__file__).resolve().parents[1] / "src" / "jobcu" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    select = re.search(r'<select id="posted-within">(.*?)</select>', html, re.DOTALL)
    assert select is not None
    html_options = [int(v) for v in re.findall(r'<option value="(\d+)">', select.group(1))]
    assert html_options == allowed

    js = (web / "app.js").read_text(encoding="utf-8")
    mapping = re.search(r"const POSTED_WITHIN = \{([^}]+)\}", js)
    assert mapping is not None
    js_keys = [int(k) for k in re.findall(r"(\d+)\s*:", mapping.group(1))]
    assert js_keys == allowed
