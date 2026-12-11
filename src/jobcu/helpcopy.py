"""A copy of Jobcu's data that a person can send to someone helping them with their searches.

Settings → Get help → Save a copy for help, one click. The copy holds what that helper needs to
see how a search went and judge its results: the database (searches, jobs, scores and the
evidence behind each, places, usage), the settings, the CV and cover letter, the log, the
person's note if they wrote one, and what a log doesn't say about their Jobcu and computer
(about.txt). It never holds keys or sign-ins: only these named
parts go in, never keys.json or chatgpt.json, and any saved key or sign-in value that turns up
inside them anyway is overwritten as a safety net.
"""

import json
import platform
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

from jobcu import __version__, db
from jobcu.ai import chatgpt_account
from jobcu.build import build_id
from jobcu.keystore import KEYS_FILENAME
from jobcu.settings import SETTINGS_FILENAME

# The files that hold keys and sign-ins. They are never copied.
SECRET_FILES = (KEYS_FILENAME, chatgpt_account.FILENAME)
# Shorter values (a provider's name, a plan's name) aren't secrets, and hiding them would hide
# ordinary text.
MIN_SECRET_LENGTH = 16

README = """\
A copy of Jobcu's data, saved on {day} with Settings → Get help → Save a copy for help.

It holds what someone helping you needs to see how your searches went:
- jobcu.db: your searches, the jobs found, their scores, places and reasons, and the AI use
- settings.json: your settings and search conditions
- documents: the CV and cover letter you gave Jobcu
- logs: Jobcu's record of what it did and of any problems
- note.txt: your note to the person helping you, if you wrote one
- about.txt: your Jobcu's version, your computer and its time zone, and the names of the keys
  you saved (never the keys themselves)

It never holds your keys or sign-ins. It does hold your documents and results, so send it only
to someone you trust, never to a public page.
"""


def file_name(day: date | None = None) -> str:
    # No spaces: browsers then get the name as it is, not encoded.
    return f"Jobcu-copy-for-help-{(day or date.today()).isoformat()}.zip"


def write_copy(folder: Path, destination: Path, day: date | None = None, note: str = "") -> None:
    """Write the copy for help of the data folder `folder` as a new ZIP file `destination`."""
    secrets = saved_secrets(folder)

    def hidden(content: bytes) -> bytes:
        # Same length, so the database stays readable around a hidden value.
        for secret in secrets:
            content = content.replace(secret, b"*" * len(secret))
        return content

    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", README.format(day=(day or date.today()).isoformat()))
        archive.writestr("about.txt", hidden(about(folder).encode()))
        if note.strip():
            archive.writestr("note.txt", hidden(note.strip().encode() + b"\n"))
        database = db.db_path(folder)
        if database.is_file():
            archive.writestr(db.DB_FILENAME, hidden(_snapshot(database)))
        for path in _copied_files(folder):
            archive.writestr(path.relative_to(folder).as_posix(), hidden(path.read_bytes()))


def about(folder: Path, now: datetime | None = None) -> str:
    """What the log doesn't say about the Jobcu and the computer that made the copy. The time
    zone matters to "Posted within" questions; keys appear by name only."""
    now = (now or datetime.now(UTC)).astimezone()
    install = "with Git" if (Path(__file__).resolve().parents[2] / ".git").exists() else (
        "from a ZIP file")
    try:
        keys = sorted(json.loads((folder / KEYS_FILENAME).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        keys = []
    chatgpt = chatgpt_account.ChatGPTAccount(folder).status()
    chatgpt_state = ("yes" if chatgpt["signed_in"] and chatgpt["plan_allowed"]
                     else "signed in (plan not allowed)" if chatgpt["signed_in"] else "no")
    return "\n".join([
        f"Jobcu {__version__}, build {build_id()}, installed {install}",
        f"Computer: {platform.platform()} ({platform.machine()}), Python "
        f"{platform.python_version()}",
        f"Saved at {now.isoformat(timespec='seconds')} by this computer's clock, time zone "
        f"{now.tzname()} (UTC{now.strftime('%z')})",
        f"Keys saved (names only): {', '.join(keys) or 'none'}",
        f"Signed in with ChatGPT: {chatgpt_state}",
    ]) + "\n"


def saved_secrets(folder: Path) -> list[bytes]:
    """Every saved key and sign-in value, longest first (so a longer one is hidden whole)."""
    values: set[str] = set()
    for name in SECRET_FILES:
        try:
            values.update(_strings(json.loads((folder / name).read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue  # missing or unreadable: the file itself is never copied anyway
    found = {value.encode() for value in values if len(value) >= MIN_SECRET_LENGTH}
    return sorted(found, key=len, reverse=True)


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _snapshot(database: Path) -> bytes:
    """The database as it is now, complete even while a search is writing to it."""
    with tempfile.TemporaryDirectory(prefix="jobcu-help-") as scratch:
        copy = Path(scratch) / db.DB_FILENAME
        with (closing(sqlite3.connect(database, timeout=30)) as source,
              closing(sqlite3.connect(copy)) as target):
            source.backup(target)
            # One file that opens anywhere, also read-only, without the -wal and -shm files
            # Jobcu's own database keeps beside it.
            target.execute("PRAGMA journal_mode = DELETE")
        return copy.read_bytes()


def _copied_files(folder: Path) -> list[Path]:
    files = [folder / SETTINGS_FILENAME]
    files += sorted((folder / "documents").glob("*"))
    files += sorted((folder / "logs").glob("jobcu.log*"))
    # Hidden names are unfinished saves, not documents.
    return [path for path in files if path.is_file() and not path.name.startswith(".")]
