"""Local post-search self-audit checks for silent source drops, waiting spikes, and flat scores."""

import json

from jobcu import db, selfaudit


def _card(score: int = 75, *, role: int = 30, seniority: int = 15, languages: int = 15,
          reqs: int = 12, location: int = 8) -> dict:
    return {
        "score": score,
        "parts": {
            "role_and_skills": role,
            "seniority": seniority,
            "languages": languages,
            "hard_requirements": reqs,
            "location_and_preferences": location,
        },
    }


def _varied_cards(count: int = 25, *, flat_part: str | None = None) -> list[dict]:
    cards = []
    for i in range(count):
        parts = {
            "role": 20 + (i % 15),
            "seniority": 8 + (i % 10),
            "languages": 8 + (i % 4) * 2,
            "reqs": 5 + (i % 8),
            "location": 5 + (i % 5),
        }
        if flat_part == "role_and_skills":
            parts["role"] = 25
        elif flat_part == "seniority":
            parts["seniority"] = 12
        elif flat_part == "languages":
            parts["languages"] = 15
        elif flat_part == "hard_requirements":
            parts["reqs"] = 15
        cards.append(_card(score=60 + (i % 30), **parts))
    return cards


def _jobs_result(*, cards=None, date_unknown=None, location_unchecked=None, sources=None) -> dict:
    return {
        "cards": list(cards or []),
        "date_unknown": list(date_unknown or []),
        "location_unchecked": list(location_unchecked or []),
        "sources": list(sources or []),
    }


def test_healthy_search_against_recent_history_emits_no_anomalies():
    sources = [
        {"source": "board_a", "name": "Board A", "status": "ok", "jobs_found": 45, "message": ""},
        {"source": "board_b", "name": "Board B", "status": "ok", "jobs_found": 18, "message": ""},
    ]
    prev = [
        _jobs_result(cards=_varied_cards(25), location_unchecked=_varied_cards(3), sources=sources),
        _jobs_result(cards=_varied_cards(22), location_unchecked=_varied_cards(2), sources=sources),
    ]
    current = _jobs_result(cards=_varied_cards(24), location_unchecked=_varied_cards(3),
                           sources=sources)
    assert selfaudit.check_anomalies(current, prev) == []


def test_silent_source_drop_is_flagged_only_when_source_reported_ok_with_no_message():
    prev = [
        _jobs_result(sources=[
            {"source": "board_a", "name": "Board A", "status": "ok", "jobs_found": 40,
             "message": ""},
            {"source": "board_b", "name": "Board B", "status": "ok", "jobs_found": 25,
             "message": ""},
            {"source": "board_c", "name": "Board C", "status": "ok", "jobs_found": 0,
             "message": ""},
        ]),
        _jobs_result(sources=[
            {"source": "board_a", "name": "Board A", "status": "ok", "jobs_found": 35,
             "message": ""},
            {"source": "board_b", "name": "Board B", "status": "ok", "jobs_found": 20,
             "message": ""},
            {"source": "board_c", "name": "Board C", "status": "ok", "jobs_found": 15,
             "message": ""},
        ]),
    ]
    current = _jobs_result(sources=[
        # Silent drop: ok, 0 jobs, no message -> must be flagged.
        {"source": "board_a", "name": "Board A", "status": "ok", "jobs_found": 0, "message": ""},
        # Explained drop: message present -> already visible to the user, must not double-flag.
        {"source": "board_b", "name": "Board B", "status": "ok", "jobs_found": 0,
         "message": "Board B had no updates recently."},
        # Sporadic source (was 0 before) -> not flagged.
        {"source": "board_c", "name": "Board C", "status": "ok", "jobs_found": 0, "message": ""},
    ])
    notes = selfaudit.check_anomalies(current, prev)
    assert len(notes) == 1
    assert "Board A" in notes[0]
    assert "Board B" not in notes[0] and "Board C" not in notes[0]


def test_waiting_card_spike_catches_near_total_waiting_even_without_history():
    # Mirrors a broken location gate trapping all cards in location_unchecked on a first search.
    current = _jobs_result(cards=[], location_unchecked=_varied_cards(30))
    notes = selfaudit.check_anomalies(current, [])
    assert len(notes) == 1
    assert "30 of 30 jobs (100%)" in notes[0]


def test_waiting_card_spike_catches_sharp_jump_against_healthy_baseline():
    prev = [_jobs_result(cards=_varied_cards(27), location_unchecked=_varied_cards(3))]
    # Jump from 10% to 50% waiting cards.
    current = _jobs_result(cards=_varied_cards(15), location_unchecked=_varied_cards(15))
    notes = selfaudit.check_anomalies(current, prev)
    assert len(notes) == 1
    assert "15 of 30 jobs (50%)" in notes[0]
    # Without a lower baseline, a moderate 50% waiting share (e.g. strict location text) isn't
    # flagged on its own.
    assert selfaudit.check_anomalies(current, []) == []


def test_waiting_card_spike_ignores_low_scoring_townless_ads_skipped_from_online_lookup():
    prev = [_jobs_result(cards=_varied_cards(27), location_unchecked=_varied_cards(2))]
    townless_low = [
        {
            **_card(score=35 + (i % 10), role=15 + (i % 10), seniority=10 + (i % 5)),
            "location_checks": [
                {"label": "In Fictional Country", "status": "verified"},
                {"label": "Board A doesn't say which town this job is in, nor does its text, "
                          "so your condition about places couldn't be checked",
                 "status": "unclear"},
            ],
        }
        for i in range(25)
    ]
    # 25 low-scoring town-less ads + 2 high-scoring waiting: healthy search, no false alarm.
    healthy = _jobs_result(cards=_varied_cards(25),
                           location_unchecked=[*townless_low, *_varied_cards(2)])
    assert selfaudit.check_anomalies(healthy, prev) == []

    # High-scoring (>= 50) town-less cards that failed online lookup still trigger the spike.
    high_townless = [{**card, "score": 65} for card in townless_low[:18]]
    broken_online = _jobs_result(cards=_varied_cards(20), location_unchecked=high_townless)
    notes = selfaudit.check_anomalies(broken_online, prev)
    assert len(notes) == 1 and "18 of 38 jobs (47%)" in notes[0]

    # Low-scoring cards waiting due to a broken travel/condition check (not missing town) still
    # trigger the spike.
    broken_travel = [
        {
            **_card(score=35 + (i % 10), role=15 + (i % 10), seniority=10 + (i % 5)),
            "location_checks": [{"label": "Travel time couldn't be checked", "status": "unclear"}],
        }
        for i in range(18)
    ]
    notes = selfaudit.check_anomalies(
        _jobs_result(cards=_varied_cards(20), location_unchecked=broken_travel), prev)
    assert len(notes) == 1 and "18 of 38 jobs (47%)" in notes[0]


def test_constant_score_part_catches_flat_role_and_history_backed_language_flattening():
    # Flat role_and_skills is always flagged once >= 20 cards are scored.
    flat_role = _jobs_result(cards=_varied_cards(25, flat_part="role_and_skills"))
    notes = selfaudit.check_anomalies(flat_role, [])
    assert len(notes) == 1 and "Role & skills" in notes[0]

    # Flat languages is NOT flagged without prior spread (e.g. English-only country).
    flat_lang = _jobs_result(cards=_varied_cards(25, flat_part="languages"))
    assert selfaudit.check_anomalies(flat_lang, []) == []

    # Flat languages IS flagged when a prior matching search showed language spread.
    prev_varied = [_jobs_result(cards=_varied_cards(25))]
    notes = selfaudit.check_anomalies(flat_lang, prev_varied)
    assert len(notes) == 1 and "Languages" in notes[0]


def test_audit_search_reads_only_matching_country_finished_history_from_db():
    def save(search_id: int, status: str, countries: list[str], jobs: dict) -> None:
        with db.connect(write=True) as conn:
            conn.execute(
                "INSERT INTO searches (id, status, form_json, started_at) VALUES (?, ?, '{}', ?)",
                (search_id, status, f"2026-12-0{search_id}T10:00:00Z"),
            )
            conn.execute(
                "INSERT INTO search_results (search_id, result_json) VALUES (?, ?)",
                (search_id, json.dumps({"result": {"location": {"countries": countries},
                                                   "jobs": jobs}})),
            )

    healthy_de = _jobs_result(
        cards=_varied_cards(25),
        sources=[{"source": "board_de", "name": "Example Board DE", "status": "ok",
                  "jobs_found": 30, "message": ""}],
    )
    healthy_gb = _jobs_result(
        cards=_varied_cards(25),
        sources=[{"source": "board_gb", "name": "Example Board GB", "status": "ok",
                  "jobs_found": 50, "message": ""}],
    )
    save(1, "finished", ["DE"], healthy_de)
    save(2, "finished", ["DE"], healthy_de)
    save(3, "finished", ["GB"], healthy_gb)
    save(4, "failed", ["DE"], _jobs_result())

    # Search 5 in DE: board_de silently drops to 0, board_gb is ignored (wrong country).
    current = _jobs_result(
        cards=_varied_cards(25),
        sources=[
            {"source": "board_de", "name": "Example Board DE", "status": "ok",
             "jobs_found": 0, "message": ""},
            {"source": "board_gb", "name": "Example Board GB", "status": "ok",
             "jobs_found": 0, "message": ""},
        ],
    )
    notes = selfaudit.audit_search(current, ["DE"], search_id=5)
    assert len(notes) == 1
    assert "Example Board DE" in notes[0]
    assert "Example Board GB" not in notes[0]
