"""What each search word brought in a saved search (wordyield.py): the jobs it found, those no
other word found, how many were shown, the good ones and the best score. With --twin, the same
search rerun in a twin folder (tools/twin_search.py) is shown beside it, word by word.

    uv run python tools/word_yield.py SEARCH_ID [--folder DATA_FOLDER]
    uv run python tools/word_yield.py SEARCH_ID --twin TWIN_FOLDER [--twin-search TWIN_ID]

Reads saved data only: no AI, no network. The words and counts are private: keep the output out
of the repository.
"""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from jobcu import paths  # noqa: E402
from jobcu.db import DB_FILENAME  # noqa: E402

COLUMNS = ("jobs", "only_this", "shown", "good", "good_only_this", "best")


def rows(folder: Path, search_id: int) -> dict[tuple[str, str], dict]:
    path = (folder / DB_FILENAME).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            found = conn.execute("SELECT * FROM search_word_yield WHERE search_id = ?",
                                 (search_id,)).fetchall()
        except sqlite3.OperationalError:
            found = []
    return {(row["word"], row["language"]): dict(row) for row in found}


def twin_id(twin: Path, search_id: int) -> int:
    reruns = json.loads((twin / "twin-searches.json").read_text(encoding="utf-8"))
    return int(reruns[str(search_id)])


def table(first: dict, second: dict | None) -> list[str]:
    words = sorted(set(first) | set(second or {}), key=lambda key: (
        -(first.get(key, {}).get("good") or 0) - ((second or {}).get(key, {}).get("good") or 0),
        -(first.get(key, {}).get("jobs") or 0), key))
    head = f"{'word':40} {'lang':4} " + " ".join(f"{name[:6]:>6}" for name in COLUMNS)
    lines = [head + (" |" + " ".join(f"{name[:6]:>6}" for name in COLUMNS) if second is not None
                     else "")]
    for key in words:
        word, language = key
        sides = [" ".join(f"{str(row[name]) if (row := side.get(key)) else '-':>6}"
                          for name in COLUMNS)
                 for side in ((first, second) if second is not None else (first,))]
        lines.append(f"{(word or '(no word: title check)')[:40]:40} {language:4} "
                     + " |".join(sides))
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("search_id", type=int)
    parser.add_argument("--folder", type=Path, default=None,
                        help="the data folder (default: Jobcu's own, or JOBCU_DATA_DIR)")
    parser.add_argument("--twin", type=Path, default=None, help="a twin folder to compare")
    parser.add_argument("--twin-search", type=int, default=None)
    args = parser.parse_args()
    folder = args.folder or paths.data_dir()
    first = rows(folder, args.search_id)
    second = None
    if args.twin is not None:
        second = rows(args.twin, args.twin_search or twin_id(args.twin, args.search_id))
    if not first and not second:
        raise SystemExit("No words were noted for this search (searches before this tool "
                         "noted none).")
    print("\n".join(table(first, second)))


if __name__ == "__main__":
    main()
