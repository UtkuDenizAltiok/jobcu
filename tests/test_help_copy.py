import io
import json
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import date

from fastapi.testclient import TestClient

from jobcu import db, helpcopy
from jobcu.app import create_app
from jobcu.keystore import KeyStore
from jobcu.paths import ensure_data_dir
from jobcu.settings import load_settings, save_settings

# Fictional values, shaped like a real key and sign-in token.
FAKE_KEY = "fictional-key-for-jobcu-tests-0123456789"
FAKE_TOKEN = "fictional-sign-in-token-for-jobcu-tests-0123456789"


def fill_data_folder():
    folder = ensure_data_dir()
    KeyStore().set("gemini", FAKE_KEY)
    (folder / "chatgpt.json").write_text(json.dumps({"tokens": {"access": FAKE_TOKEN}}),
                                         encoding="utf-8")
    save_settings(load_settings())
    with db.connect() as conn:
        conn.execute("CREATE TABLE help_probe (text TEXT)")
        # The second row is a key that should never be in the database, as if a bug had put it
        # there: the copy must still not carry it.
        conn.executemany("INSERT INTO help_probe VALUES (?)",
                         [("Electrical engineer, Erlangen",), (f"key={FAKE_KEY}",)])
    (folder / "documents").mkdir(exist_ok=True)
    (folder / "documents" / "cv.pdf").write_bytes(b"%PDF-1.4 a fictional CV")
    (folder / "documents" / ".documents-unfinished.tmp").write_text("{}", encoding="utf-8")
    (folder / "logs").mkdir(exist_ok=True)
    (folder / "logs" / "jobcu.log").write_text(
        f"Search 3 finished: 42 jobs\nrequest failed: https://maps.example/?key={FAKE_KEY}\n",
        encoding="utf-8")
    return folder


def test_a_copy_for_help_holds_searches_settings_documents_and_log_but_no_key_or_sign_in(
    tmp_path,
):
    folder = fill_data_folder()
    destination = tmp_path / "copy.zip"
    helpcopy.write_copy(folder, destination, day=date(2026, 12, 7))

    with zipfile.ZipFile(destination) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    assert set(contents) == {"README.txt", "jobcu.db", "settings.json", "documents/cv.pdf",
                             "logs/jobcu.log"}
    for content in contents.values():
        assert FAKE_KEY.encode() not in content
        assert FAKE_TOKEN.encode() not in content
    assert b"2026-12-07" in contents["README.txt"]
    assert b"Search 3 finished: 42 jobs" in contents["logs/jobcu.log"]

    (tmp_path / "jobcu.db").write_bytes(contents["jobcu.db"])
    with closing(sqlite3.connect(tmp_path / "jobcu.db")) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        rows = [row[0] for row in conn.execute("SELECT text FROM help_probe ORDER BY rowid")]
    assert rows == ["Electrical engineer, Erlangen", "key=" + "*" * len(FAKE_KEY)]


def test_a_new_data_folder_still_gives_a_copy_for_help(tmp_path):
    destination = tmp_path / "copy.zip"
    helpcopy.write_copy(ensure_data_dir(), destination)
    with zipfile.ZipFile(destination) as archive:
        assert archive.namelist() == ["README.txt"]


def test_the_copy_for_help_comes_only_from_jobcus_page_and_leaves_nothing_behind(
    tmp_path, monkeypatch,
):
    fill_data_folder()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")

    assert client.post("/api/help-copy").status_code == 403
    response = client.post("/api/help-copy", headers={"X-Jobcu": "1"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert 'filename="Jobcu-copy-for-help-' in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
    assert "jobcu.db" in names and "keys.json" not in names and "chatgpt.json" not in names
    assert list(scratch.iterdir()) == []
