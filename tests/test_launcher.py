import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from jobcu import launcher
from jobcu.app import create_app
from jobcu.build import build_id


def test_bad_personal_data_location_stops_with_a_plain_message(monkeypatch, capsys):
    def invalid():
        raise ValueError("Jobcu's personal data folder must be outside a Git repository.")

    monkeypatch.setattr(launcher, "ensure_data_dir", invalid)
    assert launcher.main() == 1
    assert "outside a Git repository" in capsys.readouterr().out


def test_find_free_port_gives_a_usable_port():
    port = launcher.find_free_port()
    assert launcher.is_port_free(port)


def test_busy_port_is_detected():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((launcher.HOST, 0))
        sock.listen()
        assert not launcher.is_port_free(sock.getsockname()[1])


def test_no_jobcu_answers_on_an_unused_port():
    assert launcher.running_jobcu_version(launcher.find_free_port()) is None


def test_jobcu_starts_answers_and_stops():
    env = {**os.environ, "JOBCU_SELFTEST": "1"}
    result = subprocess.run(
        [sys.executable, "-m", "jobcu"],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Self-test passed." in result.stdout


def test_health_tells_the_build_so_old_versions_can_be_recognised():
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    assert client.get("/api/health").json()["build"] == build_id()
    # Without a launcher there is nothing to stop.
    assert client.post("/api/shutdown", headers={"X-Jobcu": "1"}).status_code == 409


def test_a_running_jobcu_can_be_asked_to_stop():
    port = launcher.find_free_port()
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host=launcher.HOST, port=port, log_level="error"))
    app.state.request_shutdown = lambda: setattr(server, "should_exit", True)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert launcher.running_jobcu(port)
    assert launcher.stop_running_jobcu(port)
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_launchers_update_a_git_copy_first_but_never_ask_or_touch_local_changes():
    # The owner's copy should run the newest version after merged updates (docs/ENGINEERING.md,
    # 2026-09-24): an update from GitHub before starting, only on main with nothing changed
    # locally, never asking for a password, and never during the self-test.
    root = Path(__file__).resolve().parents[1]
    mac = (root / "Start Jobcu.command").read_text(encoding="utf-8")
    windows = (root / "Start Jobcu.bat").read_text(encoding="utf-8")
    for script in (mac, windows):
        assert "git pull --ff-only --quiet" in script
        assert "GIT_TERMINAL_PROMPT=0" in script
        assert "JOBCU_SELFTEST" in script and ".git" in script and '"main"' in script
    assert "git status --porcelain --untracked-files=no" in mac
    assert "git diff --quiet HEAD" in windows
    assert mac.index("update_from_github\n\n") < mac.index("uv run --frozen")
    assert windows.index("git pull") < windows.index("uv run --frozen")


@pytest.mark.parametrize("git_metadata", [None, "directory", "file"])
@pytest.mark.parametrize("selftest", [False, True])
def test_zip_update_reminder_runs_without_network_and_preserves_startup(
    tmp_path, git_metadata, selftest,
):
    root = Path(__file__).resolve().parents[1]
    name = "Start Jobcu.bat" if os.name == "nt" else "Start Jobcu.command"
    script = tmp_path / name
    script.write_bytes((root / name).read_bytes())
    if git_metadata == "directory":
        (tmp_path / ".git").mkdir()
    elif git_metadata == "file":
        (tmp_path / ".git").write_text("gitdir: absent-test-worktree\n", encoding="utf-8")
    env = {**os.environ, "JOBCU_SELFTEST": "1" if selftest else "0"}
    # Replace only the local helper. The actual launcher must reach it with its usual args;
    # no installation, app server, source or provider request can run in this test.
    if os.name == "nt":
        (tmp_path / "uv.cmd").write_text(
            "@echo off\necho LOCAL_HELPER_STUB %*\nexit /b 0\n", encoding="utf-8",
        )
        command = ["cmd", "/d", "/c", str(script)]
    else:
        stub = tmp_path / "helper-stub.sh"
        stub.write_text(
            'uv() { echo "LOCAL_HELPER_STUB $*"; }\n'
            'git() { return 1; }\n'
            'curl() { echo "UNEXPECTED_INSTALL"; return 1; }\n', encoding="utf-8",
        )
        env["BASH_ENV"] = str(stub)
        command = ["bash", str(script)]
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LOCAL_HELPER_STUB run --frozen --no-dev --quiet jobcu" in result.stdout
    assert "UNEXPECTED_INSTALL" not in result.stdout
    reminder = "This Jobcu folder does not update automatically."
    if git_metadata is None and not selftest:
        assert reminder in result.stdout
        assert "https://github.com/UtkuDenizAltiok/jobcu" in result.stdout
        assert "install-and-start.md" in result.stdout
        assert result.stdout.index(reminder) < result.stdout.index("Preparing Jobcu.")
    else:
        assert reminder not in result.stdout


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="no hang-up signal on this system")
def test_closing_the_window_stops_jobcu_cleanly_and_says_so_in_the_log(tmp_path):
    port = launcher.find_free_port()
    env = {**os.environ, "JOBCU_DATA_DIR": str(tmp_path), "JOBCU_NO_BROWSER": "1"}
    env.pop("JOBCU_SELFTEST", None)
    # Its own port: never the person's running Jobcu, which it would otherwise replace.
    code = f"import sys, jobcu.launcher as l; l.PREFERRED_PORT = {port}; sys.exit(l.main())"
    process = subprocess.Popen([sys.executable, "-c", code], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 60
        while launcher.running_jobcu(port) is None:
            assert process.poll() is None and time.monotonic() < deadline, process.stderr.read()
            time.sleep(0.2)
        process.send_signal(signal.SIGHUP)  # what the terminal sends when its window closes
        assert process.wait(timeout=30) == 0
    finally:
        if process.poll() is None:
            process.kill()
    log = (tmp_path / "logs" / "jobcu.log").read_text(encoding="utf-8")
    assert f"running on port {port}" in log
    assert "Jobcu stopped: its window was closed" in log


@pytest.mark.skipif(os.name != "nt", reason="the Windows start file runs only on Windows")
def test_a_windows_git_copy_without_git_says_it_cant_update_and_still_starts(tmp_path):
    # Before, it started the version it had without a word, so its person thought it was current.
    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "Start Jobcu.bat"
    script.write_bytes((root / "Start Jobcu.bat").read_bytes())
    (tmp_path / ".git").mkdir()
    (tmp_path / "uv.cmd").write_text(
        "@echo off\necho LOCAL_HELPER_STUB %*\nexit /b 0\n", encoding="utf-8",
    )
    system = os.environ["SystemRoot"]
    # Git is nowhere: not on PATH, nor in the folders its installer uses.
    env = {
        "SystemRoot": system,
        "PATH": f"{tmp_path};{system}\\System32",
        "PATHEXT": os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD"),
        "ProgramFiles": str(tmp_path),
        "LOCALAPPDATA": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "JOBCU_SELFTEST": "0",
    }
    result = subprocess.run(["cmd", "/d", "/c", str(script)], env=env, capture_output=True,
                            text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Git isn't installed on this computer" in result.stdout
    assert "LOCAL_HELPER_STUB run --frozen --no-dev --quiet jobcu" in result.stdout
