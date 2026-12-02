"""Runs one real search again with a second AI setup, on the same job sites' answers, to compare
two AI setups (a twin search).

1. Right before the search, copy the data folder for the second setup, and arm the comparison
   capture for the search:

       uv run python tools/twin_search.py prepare TWIN_FOLDER

   The twin starts from the same memory as the search (jobs shown before, employers, search
   words, travel times): the database, settings, documents and the keys of job sites and maps.
   Nothing else is copied: no AI key, no ChatGPT sign-in, no capture, log or private notes. A twin
   folder prepared before keeps its own AI choices, keys and sign-in. Then run the search in
   Jobcu as usual: its capture keeps every answer the job sites give it (source_answers).

2. Open Jobcu on the twin folder, choose its AI setup in its Settings, and once the search has
   finished, run it again there:

       uv run python tools/twin_search.py serve TWIN_FOLDER [--port 8766]
       uv run python tools/twin_search.py serve TWIN_FOLDER --rerun SEARCH_ID

   With --rerun, the twin Jobcu starts the same search (its form and start, so the same window of
   new ads) with its own AI setup. Each request the first search sent gets that search's answer
   from the capture, without asking the site again; anything else (other search words, other
   ads read in full) goes to the site as usual, at its pace. No AI answer passes between the two
   setups. The search shows in the twin Jobcu's page like any other.

3. Compare the results:

       uv run python tools/twin_search.py compare TWIN_FOLDER SEARCH_ID [--out report.md]

The first search's folder is the normal data folder, JOBCU_DATA_DIR, or --from FOLDER. Both
folders and the report hold private data: keep them out of the repository.
"""

import argparse
import json
import os
import shutil
import sqlite3
import statistics
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from jobcu import paths, source_answers  # noqa: E402
from jobcu.db import DB_FILENAME  # noqa: E402
from jobcu.keystore import KeyStore  # noqa: E402
from jobcu.settings import (  # noqa: E402
    SETTINGS_FILENAME,
    SearchForm,
    load_settings,
    save_settings,
)

AI_KEY_PREFIX = "ai_"
DOCUMENTS = "documents"
# Which twin search reran which search: {first search's id: twin search's id}.
RERUNS_FILENAME = "twin-searches.json"
PORT = 8766


def _read_only(folder: Path) -> sqlite3.Connection:
    conn = sqlite3.connect((folder / DB_FILENAME).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _in_a_repository(folder: Path) -> bool:
    return any((parent / ".git").exists() for parent in (folder, *folder.parents))


def prepare(first: Path, twin: Path) -> list[str]:
    """Copies what a search needs from the first search's folder into the twin folder, and
    nothing private beyond it. Returns what the person should know."""
    first, twin = first.resolve(), twin.resolve()
    if twin == first or twin.is_relative_to(first) or first.is_relative_to(twin):
        raise SystemExit("The twin folder must be a folder of its own, apart from the data folder.")
    if _in_a_repository(twin):
        raise SystemExit("The twin folder holds private data: choose one outside any repository.")
    if not (first / DB_FILENAME).is_file():
        raise SystemExit(f"No Jobcu data in {first}.")
    with closing(_read_only(first)) as conn:
        if conn.execute("SELECT COUNT(*) FROM searches WHERE status = 'running'").fetchone()[0]:
            raise SystemExit("A search is running in Jobcu. Prepare the twin before the search "
                             "starts, or after Jobcu has finished it and before the next one.")
        newest = conn.execute("SELECT MAX(id) FROM searches").fetchone()[0] or 0
    notes = []
    earlier = load_settings(twin) if (twin / SETTINGS_FILENAME).is_file() else None
    twin.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        twin.chmod(0o700)

    # The database as it is now, consistent even while Jobcu is open.
    copying = twin / (DB_FILENAME + ".copying")
    copying.unlink(missing_ok=True)
    with closing(_read_only(first)) as source, closing(sqlite3.connect(copying)) as target:
        source.backup(target)
    os.replace(copying, twin / DB_FILENAME)

    chosen = load_settings(first)
    if earlier is not None:
        chosen.ai = earlier.ai  # the twin's own AI setup stays
        notes.append(f"The twin keeps its AI setup: {_setup(chosen.ai)}.")
    else:
        notes.append("Choose the twin's AI setup in its Settings (serve). Its AI keys aren't "
                     "copied: the twin never uses the first search's AI.")
    save_settings(chosen, twin)

    shutil.rmtree(twin / DOCUMENTS, ignore_errors=True)
    if (first / DOCUMENTS).is_dir():
        shutil.copytree(first / DOCUMENTS, twin / DOCUMENTS)

    source_keys, twin_keys = KeyStore(first), KeyStore(twin)
    for name in twin_keys.names():
        if not name.startswith(AI_KEY_PREFIX):
            twin_keys.delete(name)
    for name in source_keys.names():
        if not name.startswith(AI_KEY_PREFIX):
            twin_keys.set(name, source_keys.get(name))
    notes.append(f"The twin starts from the memory after search {newest}. Run the next search "
                 "in Jobcu with the comparison capture armed, then `serve --rerun` it here.")
    return notes


def _setup(ai) -> str:
    models = [ai.model] + ([ai.reasoning_model] if ai.reasoning_model else [])
    return (f"{ai.provider} {' / '.join(models)} (everyday steps {ai.scoring_effort}, careful "
            f"steps {ai.reasoning_effort})")


def first_search(first: Path, search_id: int) -> tuple[SearchForm, datetime, Path]:
    """The search to run again: its form, its start and its kept job-site answers."""
    with closing(_read_only(first)) as conn:
        row = conn.execute("SELECT form_json, status FROM searches WHERE id = ?",
                           (search_id,)).fetchone()
        saved = conn.execute("SELECT result_json FROM search_results WHERE search_id = ?",
                             (search_id,)).fetchone()
    if row is None or saved is None:
        raise SystemExit(f"Search {search_id} isn't saved in {first}.")
    if row["status"] == "running":
        raise SystemExit(f"Search {search_id} is still running: rerun it once it has finished.")
    captures = list((first / "review-captures").glob(f"search-{search_id}-*"))
    answers = [folder / source_answers.FILENAME for folder in captures
               if (folder / source_answers.FILENAME).is_file()]
    if len(answers) != 1:
        raise SystemExit(f"Search {search_id} has no capture with the job sites' answers: arm "
                         "the comparison capture before the search you want to rerun.")
    started = datetime.fromisoformat(json.loads(saved["result_json"])["started_at"])
    return SearchForm.model_validate_json(row["form_json"]), started, answers[0]


def check_twin(twin: Path, search_id: int) -> None:
    """The twin must have been copied before the search began, and only once after the one
    before it: a later copy would know the search's jobs as shown before."""
    with closing(_read_only(twin)) as conn:
        newest = conn.execute("SELECT MAX(id) FROM searches").fetchone()[0] or 0
    reruns = _reruns(twin)
    if str(search_id) in reruns:
        raise SystemExit(f"The twin has rerun search {search_id} already "
                         f"(its search {reruns[str(search_id)]}).")
    if newest != search_id - 1:
        raise SystemExit(f"The twin was copied after search {newest}, not right before search "
                         f"{search_id}: prepare a twin right before the next search instead.")


def _reruns(twin: Path) -> dict[str, int]:
    try:
        return json.loads((twin / RERUNS_FILENAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _remember_rerun(twin: Path, search_id: int, twin_id: int) -> None:
    reruns = _reruns(twin) | {str(search_id): twin_id}
    (twin / RERUNS_FILENAME).write_text(json.dumps(reruns, indent=1), encoding="utf-8")


def rerun(first: Path, twin: Path, search_id: int):
    """Starts the first search again in the twin's Jobcu (its data folder is the current one),
    with the twin's AI setup, on the first search's answers and from its start."""
    from jobcu import review_capture, search
    from jobcu.ai.client import check_setup
    from jobcu.ai.usage import UsageLog

    form, started, answers = first_search(first, search_id)
    check_twin(twin, search_id)
    settings = load_settings()
    # One small connection test, so a missing sign-in or key stops here, not mid-search.
    checked = check_setup(settings, usage_log=UsageLog())
    if not checked.ok:
        raise SystemExit(f"The twin's AI setup doesn't answer yet: {checked.message}")
    replay = source_answers.Replay(answers)
    search.manager = search.SearchManager(replay=replay)
    # The twin's own requests and answers, so each setup's AI requests can also be sent to the
    # other setup step by step (tools/compare_providers.py).
    if not review_capture.is_armed():
        review_capture.arm_next_search()
    run = search.manager.start(form, started_at=started)
    _remember_rerun(twin, search_id, run.id)
    print(f"Twin search {run.id} started: search {search_id} again with {_setup(settings.ai)}, "
          f"from {started.isoformat()}, on {replay.total} kept answers.")
    if datetime.now(UTC).date() != started.astimezone(UTC).date():
        print("Midnight (UTC) has passed since that search started: jobs first seen on a list "
              "without dates are dated by the twin's reading, a day later than there.")
    return run


def serve(first: Path, twin: Path, port: int, rerun_id: int | None) -> None:
    """Jobcu on the twin folder; with `rerun_id`, running that search again."""
    os.environ[paths.DATA_DIR_ENV] = str(twin)
    import uvicorn

    from jobcu.app import create_app
    from jobcu.logs import setup_logging

    setup_logging()
    if rerun_id is not None:
        rerun(first, twin, rerun_id)
    print(f"Twin Jobcu: http://127.0.0.1:{port}/  (data: {twin})")
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")


# --- Comparison -------------------------------------------------------------------------------


def _saved(folder: Path, search_id: int) -> tuple[dict, dict | None, list[dict]]:
    """A search's snapshot, its pool (only a folder's newest search keeps one) and AI usage."""
    with closing(_read_only(folder)) as conn:
        row = conn.execute("SELECT result_json FROM search_results WHERE search_id = ?",
                           (search_id,)).fetchone()
        pool = conn.execute("SELECT pool_json FROM search_pool WHERE search_id = ?",
                            (search_id,)).fetchone()
        usage = [dict(item) for item in conn.execute(
            "SELECT step, provider, model, COUNT(*) AS requests, SUM(input_tokens) AS input, "
            "SUM(output_tokens) AS output, SUM(reasoning_tokens) AS reasoning, "
            "SUM(web_searches) AS web_searches FROM ai_usage WHERE search_id = ? "
            "GROUP BY step, provider, model ORDER BY step", (search_id,))]
    if row is None:
        raise SystemExit(f"Search {search_id} isn't saved in {folder}.")
    return json.loads(row[0]), json.loads(pool[0]) if pool else None, usage


def _links(card: dict) -> set[str]:
    links = {card["main_link"]["url"]} if card.get("main_link") else set()
    return links | {link["url"] for link in card.get("also_on") or [] if link.get("url")}


def _pool_links(job: dict) -> set[str]:
    group = job["group"]
    links = {copy["url"] for copy in group["copies"] if copy.get("url")}
    return links | {f"{copy['source']}:{copy['source_job_id']}" for copy in group["copies"]
                    if copy.get("source_job_id")}


def _fate(pool: dict | None, snapshot: dict, links: set[str]) -> str:
    """What a search made of a job the other search showed."""
    jobs = snapshot["result"]["jobs"]
    for kind, label in (("ruled_out_by_conditions", "ruled out by a condition about places"),
                        ("location_unchecked", "listed with its place unchecked"),
                        ("date_unknown", "listed apart: posting date unknown"),
                        ("hidden", "hidden: the person dismissed it")):
        for card in jobs.get(kind) or []:
            if _links(card) & links:
                return f"{label} (score {card.get('score', '-')})"
    if pool is None:
        return "not among the cards (its pool isn't kept any more)"
    for job in pool["jobs"]:
        if not (_pool_links(job) & links):
            continue
        if job.get("same_as") is not None:
            return "joined with another job of its search"
        if job.get("unrelated"):
            return "judged unrelated by the quick check"
        if job.get("scored"):
            return f"scored {job['scored'].get('score')} but not shown"
        return "kept, then left before scoring (place, date or an unusable route)"
    return "not found, or left out by the search rules"


def _card_line(card: dict) -> str:
    return (f"{card['title'][:70]} | {card.get('company') or '-'} | "
            f"{card.get('location') or '-'}")


def _words(snapshot: dict) -> set[tuple[str, str]]:
    return {(term["language"], term["text"].casefold())
            for term in snapshot["result"].get("search_words") or []}


def _usage_line(usage: list[dict]) -> str:
    requests = sum(item["requests"] for item in usage)
    tokens = sum((item["input"] or 0) + (item["output"] or 0) for item in usage)
    searches = sum(item["web_searches"] or 0 for item in usage)
    models = sorted({f"{item['provider']} {item['model']}" for item in usage})
    return (f"{requests} AI requests, {tokens:,} tokens, {searches} web searches "
            f"({', '.join(models) or 'none'})")


def compare(first: Path, search_id: int, twin: Path, twin_id: int, *, top: int = 25) -> str:
    one, one_pool, one_usage = _saved(first, search_id)
    two, two_pool, two_usage = _saved(twin, twin_id)
    cards_one, cards_two = one["result"]["jobs"]["cards"], two["result"]["jobs"]["cards"]
    pairs, only_one, matched = [], [], set()
    for card in cards_one:
        partner = next((i for i, other in enumerate(cards_two)
                        if i not in matched and _links(other) & _links(card)), None)
        if partner is None:
            only_one.append(card)
        else:
            matched.add(partner)
            pairs.append((card, cards_two[partner]))
    only_two = [card for i, card in enumerate(cards_two) if i not in matched]

    out = [f"# Search {search_id} and its twin {twin_id}", ""]
    out.append(f"Same form and start ({one['started_at']} / {two['started_at']}).")
    out += ["", "| | First search | Twin |", "|---|---|---|",
            f"| AI | {_usage_line(one_usage)} | {_usage_line(two_usage)} |",
            f"| Status | {one['status']} | {two['status']} |",
            f"| Minutes | {sum(s['elapsed_seconds'] for s in one['steps']) / 60:.0f} | "
            f"{sum(s['elapsed_seconds'] for s in two['steps']) / 60:.0f} |"]
    steps_two = {step["id"]: step for step in two["steps"]}
    for step in one["steps"]:
        other = steps_two.get(step["id"], {})
        out.append(f"| {step['label']} | {step['elapsed_seconds'] / 60:.1f} min: "
                   f"{step.get('detail') or step['status']} | "
                   f"{other.get('elapsed_seconds', 0) / 60:.1f} min: "
                   f"{other.get('detail') or other.get('status', '-')} |")
    counts_one, counts_two = one["result"]["jobs"]["counts"], two["result"]["jobs"]["counts"]
    for name in ("ads_found", "different_jobs", "unrelated", "not_scored", "shown"):
        out.append(f"| {name.replace('_', ' ')} | {counts_one.get(name, '-')} | "
                   f"{counts_two.get(name, '-')} |")

    words_one, words_two = _words(one), _words(two)
    out += ["", "## Search words", "",
            f"{len(words_one)} and {len(words_two)}; {len(words_one & words_two)} the same.", "",
            "Only the first: " + ", ".join(sorted(text for _, text in words_one - words_two)), "",
            "Only the twin: " + ", ".join(sorted(text for _, text in words_two - words_one))]

    differences = [two_card["score"] - one_card["score"] for one_card, two_card in pairs
                   if one_card.get("score") is not None and two_card.get("score") is not None]
    out += ["", "## Jobs shown", "",
            f"First {len(cards_one)}, twin {len(cards_two)}; both {len(pairs)}, only the first "
            f"{len(only_one)}, only the twin {len(only_two)}."]
    if differences:
        within = sum(abs(d) <= 5 for d in differences)
        out.append(f"Scores of jobs both showed: the twin's minus the first's "
                   f"{statistics.mean(differences):+.1f} on average, "
                   f"{statistics.mean(abs(d) for d in differences):.1f} apart, "
                   f"{within} of {len(differences)} within 5 points.")
    best_one = {id(card) for card in cards_one[:top]}
    best_two = {id(card) for card in cards_two[:top]}
    both_best = sum(1 for a, b in pairs if id(a) in best_one and id(b) in best_two)
    out.append(f"Of each search's best {top}, {both_best} are the same jobs.")

    out += ["", "### Both showed (by the higher score)", "",
            "| First | Twin | Job |", "|---:|---:|---|"]
    for one_card, two_card in sorted(pairs, key=lambda pair: -max(
            pair[0].get("score") or 0, pair[1].get("score") or 0)):
        out.append(f"| {one_card.get('score', '-')} | {two_card.get('score', '-')} | "
                   f"{_card_line(one_card)} |")
    for label, cards, pool, snapshot in (
            ("Only the first showed", only_one, two_pool, two),
            ("Only the twin showed", only_two, one_pool, one)):
        out += ["", f"### {label}", "", "| Score | Job | The other search |", "|---:|---|---|"]
        for card in cards:
            out.append(f"| {card.get('score', '-')} | {_card_line(card)} | "
                       f"{_fate(pool, snapshot, _links(card))} |")
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--from", dest="first", type=Path, default=None,
                        help="the first search's data folder (default: Jobcu's own)")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_command = commands.add_parser("prepare")
    prepare_command.add_argument("twin", type=Path)
    serve_command = commands.add_parser("serve")
    serve_command.add_argument("twin", type=Path)
    serve_command.add_argument("--port", type=int, default=PORT)
    serve_command.add_argument("--rerun", type=int, default=None, metavar="SEARCH_ID")
    compare_command = commands.add_parser("compare")
    compare_command.add_argument("twin", type=Path)
    compare_command.add_argument("search", type=int)
    compare_command.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    first = (args.first or paths.data_dir()).resolve()
    twin = args.twin.expanduser().resolve()
    if args.command == "prepare":
        for note in prepare(first, twin):
            print(note)
    elif args.command == "serve":
        serve(first, twin, args.port, args.rerun)
    else:
        reruns = _reruns(twin)
        if str(args.search) not in reruns:
            raise SystemExit(f"The twin hasn't rerun search {args.search}.")
        report = compare(first, args.search, twin, reruns[str(args.search)])
        if args.out:
            args.out.write_text(report, encoding="utf-8")
            print(f"Written to {args.out}")
        else:
            print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
