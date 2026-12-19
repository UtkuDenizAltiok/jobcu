"""The person's own Antigravity CLI (`agy`) on this computer, which lets Jobcu's AI requests run
on their Google AI / Gemini plan (or personal Google account quota) instead of a paid API key.

Google's Antigravity Additional Terms of Service (antigravity.google/terms) and FAQ
(antigravity.google/docs/faq), read 2026-12-02 and re-read 2026-12-15, forbid using Antigravity
credentials or OAuth tokens in third-party software, modifying or bypassing the runtime,
repurposing the harness as a raw model proxy for an external agent loop or inference backend, or
sharing/pooling/reselling entitlements, and explicitly permit running the unmodified Antigravity
harness through its supported interfaces, including Antigravity CLI in headless mode (`agy -p`)
and calling it as a tool or subagent from another harness. Violations may suspend Antigravity
access (with an appeal path) and do not affect the broader Google account. Direct OAuth sign-in
to a Gemini plan from an unlisted app is not permitted (Google's AI Ultra third-party pilot covers
only its listed apps and excludes Google Search grounding), so Jobcu:

- runs the person's own installed, unmodified `agy`, found on PATH or where Google's installer
  puts it. It never installs, modifies or ships `agy`, never reads its credentials or keyring, and
  the person signs in through `agy login` in a terminal, never in Jobcu;
- uses the personal Google account's plan and nothing else. Every invocation strips API-key,
  custom-endpoint, ADC and Google Cloud environment variables and passes a temporary `--settings`
  file forcing `"modelProvider": ""` and `"useG1Credits": false` (never saved to disk). Setup
  checks require a Google OAuth sign-in (`agy login --status`) and a working personal quota reply
  from `agy usage --json` (which rejects Gemini API keys and pay-as-you-go cloud billing);
- locks down headless runs against untrusted ad text: an empty working folder, `--sandbox`,
  `--disable-slash-commands`, `"agentMode": ""`, `"allowNonWorkspaceAccess": false`, and
  `permissions.deny` on file, command, MCP, browser and URL-fetch actions (`toolPermission` is
  `"strict"` for structured answers and `"request-review"` for web research so `search_web` can
  run). Prompts go over standard input (`--input-format stream-json`), avoiding Windows'
  command-line length limit;
- runs one request at a time, removes each saved conversation it created afterwards
  (`agy conversations clean --yes <id>`), and holds back further runs until the quota resets once
  a plan limit is hit.
"""

import json
import logging
import os
import queue
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from jobcu.ai.base import (
    AIAuthError,
    AIPlanLimit,
    AIUnavailable,
)

log = logging.getLogger(__name__)

USAGE_PAGE = "https://antigravity.google/docs/plans"
INSTALL_PAGE = "https://antigravity.google/docs/getting-started?tab=cli"
HELP_PAGE = "https://antigravity.google/docs/faq"
SIGN_IN_COMMAND = "agy login"

# `agy usage --json` was added in 1.5.22; `--settings`, `login --status` and `conversations clean`
# are all present from 1.5.22 onward (verified on 1.5.31, 2026-12-15).
MIN_VERSION = (1, 5, 22)

# Fallback Gemini models shown only when `agy models` returns an empty list on a working sign-in.
# Helium and Hydrogen are first because they are included on every tier (including Free/Plus) and
# stretch the plan's quota furthest.
PLAN_MODELS = {
    "gemini-helium": "Gemini Helium",
    "gemini-4-hydrogen": "Gemini 4 Hydrogen",
    "gemini-4-carbon": "Gemini 4 Carbon",
    "gemini-4-neon": "Gemini 4 Neon",
}
_PREFERRED_ORDER = tuple(PLAN_MODELS)
_EFFORT_SUFFIX = re.compile(r"-(?:low|medium|high|xhigh|max)$", re.IGNORECASE)
_LABEL_EFFORT = re.compile(r"\s*\((?:Low|Medium|High|XHigh|Extra|Max)\)\s*$", re.IGNORECASE)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SIGNED_IN_LINE = re.compile(r"signed in as\s+([^\s()]+)\s*\(([^)]+)\)", re.IGNORECASE)
_CONVERSATION_ID = re.compile(r"[A-Za-z0-9-]{8,128}")
_MARKDOWN_LINK = re.compile(r"\[([^\]]{1,200})\]\((https?://[^\s)]+)\)")
_BARE_URL = re.compile(r"https?://[^\s<>)\"']+")
_GEMINI_SLUG = re.compile(r"gemini-[a-z0-9][a-z0-9.-]*")

CHECK_SECONDS = 25
CLEAN_SECONDS = 10
STATUS_SECONDS = 300
# Non-research structured calls run no tools or web searches and typically finish in 10-40 s;
# a shorter idle ceiling lets a silently stalled CLI process recover promptly without risking
# slower multi-search research calls.
STRUCTURED_IDLE_SECONDS = 150
IDLE_SECONDS = 360
TASK_SECONDS = 20 * 60
EXIT_SECONDS = 30
STDERR_CHARS = 4000

# Permissions denied on every Jobcu-started `agy` session so untrusted job ads cannot touch files,
# run commands, call MCP servers, open a browser or fetch arbitrary third-party URLs.
_DENIED_ACTIONS = (
    "read_file(*)",
    "write_file(*)",
    "command(*)",
    "mcp(*)",
    "read_url(*)",
    "execute_url(*)",
    "download_url(*)",
)
_UNSAFE_PERMISSION_MODES = frozenset({"always-proceed", "auto", "accept-edits",
                                      "proceed-in-sandbox"})

# Environment variable prefixes that can redirect `agy` to an API key, custom endpoint, Google
# Cloud project, ADC or another Antigravity session. None are passed on to `agy`.
_STRIPPED_PREFIXES = ("GEMINI_", "GOOGLE_", "AGY_", "ANTIGRAVITY_", "VERTEX_", "CLOUD_SDK_")
_RUN_ENV = {
    "NO_COLOR": "1",
    "AGY_CLI_GRAPHICS": "off",
    "AGY_CLI_OSC94": "off",
}

MSG_NOT_FOUND = ("Jobcu couldn't find Antigravity CLI (agy) on this computer. Install it with "
                 "Google's installer, sign in with your Google account, then choose "
                 "\"Check again\".")
MSG_SHIM = ("Jobcu found Antigravity CLI installed as a shell shim, which it can't run safely on "
            "Windows. Please install Antigravity CLI with Google's installer, then choose "
            "\"Check again\".")
MSG_TOO_OLD = ("Your Antigravity CLI (version {version}) is too old for Jobcu. In a terminal, "
               "run \"agy update\", then choose \"Check again\".")
MSG_WONT_RUN = ("Jobcu couldn't run Antigravity CLI on this computer. Check that it works in a "
                "terminal (\"agy --version\"), then choose \"Check again\".")
MSG_SIGN_IN = (f"Antigravity CLI isn't signed in. In a terminal, run \"{SIGN_IN_COMMAND}\" and "
               "sign in with your personal Google account, then choose \"Check again\".")
MSG_PAID_SIGN_IN = ("Antigravity CLI on this computer is signed in with {how}, not a personal "
                    "Google account plan. Jobcu refuses pay-per-use or cloud-billed sign-ins here: "
                    f"in a terminal, run \"agy logout\" and then \"{SIGN_IN_COMMAND}\" with your "
                    "personal Google account.")
MSG_NO_QUOTA = ("Antigravity CLI didn't report a personal Google account quota (this happens with "
                "API keys, Pay As You Go Google Cloud projects, or when the CLI can't reach "
                "Google). Sign in with a personal Google account and choose \"Check again\".")
MSG_SIGN_IN_AGAIN = (f"Your Google sign-in in Antigravity CLI has ended. In a terminal, run "
                     f"\"{SIGN_IN_COMMAND}\" to sign in again, then continue the search.")
MSG_PERMISSIONS = ("Antigravity CLI didn't apply Jobcu's safe permission mode, so Jobcu stopped "
                   "the request before it could run tools. Update Antigravity CLI and try again.")
MSG_MODEL = ("On a Gemini plan Jobcu uses single Gemini models (such as Gemini Helium, Hydrogen, "
             "Carbon or Neon), not Orchestrator or third-party models. Please pick one from the "
             "model list.")
MSG_LIMIT = ("Your Gemini plan's usage limit is reached{until}. Jobcu keeps what it found and "
             "continues by itself once your quota resets. This allowance is shared with your own "
             "Antigravity sessions.")
MSG_TIMEOUT = "Antigravity CLI took too long to answer, so Jobcu stopped that request."


@dataclass
class SearchCall:
    """One `search_web` call Antigravity ran: its query and any pages reported in its output."""

    query: str
    pages: list[tuple[str, str]] = field(default_factory=list)  # (url, title)


@dataclass
class RunReport:
    """What one Antigravity CLI run reported, read from its NDJSON stream as it came."""

    conversation_id: str | None = None
    init: dict | None = None
    result: dict | None = None
    searches: list[SearchCall] = field(default_factory=list)
    fetched: list[str] = field(default_factory=list)
    stderr: str = ""
    exit_code: int | None = None


_status_lock = threading.Lock()
_status: tuple[float, dict] | None = None
_pause_lock = threading.Lock()
_paused: tuple[float, str] | None = None
# One headless `agy` task runs at a time across the process to keep requests polite and avoid
# concurrent spikes on a single personal plan.
_run_lock = threading.Lock()


def find_agy(*, windows: bool | None = None) -> tuple[list[str] | None, bool]:
    """The command that runs the person's own `agy`, and whether only a Windows script shim was
    found (Windows runs `.cmd`/`.bat`/`.ps1` through a shell that can alter arguments)."""
    home = Path.home()
    if windows is None:
        windows = os.name == "nt"
    candidates = [found] if (found := shutil.which("agy")) else []
    if windows:
        local = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        for folder in (Path(local) / "agy" / "bin", home / ".local" / "bin"):
            candidates += [str(folder / "agy.exe"), str(folder / "agy")]
    else:
        candidates += [str(home / ".local" / "bin" / "agy"), "/opt/homebrew/bin/agy",
                       "/usr/local/bin/agy"]
    shim = False
    for candidate in candidates:
        path = Path(candidate)
        if not path.is_file():
            continue
        if windows and path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
            shim = True
            continue
        if not windows and not os.access(path, os.X_OK):
            continue
        return [str(path)], False
    return None, shim


def on_terminal_path(command: list[str]) -> bool:
    """Whether a terminal runs this `agy` when the person types "agy"."""
    found = shutil.which("agy")
    try:
        return bool(found) and Path(found).resolve() == Path(command[0]).resolve()
    except OSError:
        return False


def terminal_command(command: list[str] | None, args: str, *, home: str | None = None,
                     windows: bool | None = None) -> str:
    """What to type in a terminal to run this `agy` with `args`: "agy <args>" when a terminal
    finds it on PATH, else its full path."""
    if not command or on_terminal_path(command):
        return f"agy {args}"
    if windows is None:
        windows = os.name == "nt"
    if windows:
        path = command[0]
        return f'& "{path}" {args}' if " " in path else f"{path} {args}"
    path, home_dir = PurePosixPath(command[0]), PurePosixPath(home or Path.home())
    shown = f"~/{path.relative_to(home_dir)}" if path.is_relative_to(home_dir) else str(path)
    if " " in shown:
        shown = shlex.quote(str(path))
    return f"{shown} {args}"


def for_this_computer(message: str, command: list[str] | None) -> str:
    """Replace short `agy` commands in `message` with ones a terminal on this computer can run."""
    for args in ("login", "logout", "update", "--version"):
        message = message.replace(f'"agy {args}"', f'"{terminal_command(command, args)}"')
    return message


def plan_environment(extra: Mapping[str, str] | None = None,
                     base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for one `agy` run: no API keys, custom endpoints, ADC or cloud project
    variables that could ever bill money outside the person's personal Google account."""
    source = os.environ if base is None else base
    environment = {name: value for name, value in source.items()
                   if not name.upper().startswith(_STRIPPED_PREFIXES)}
    environment.update(_RUN_ENV)
    environment.update(extra or {})
    return environment


def session_settings(*, research: bool = False) -> dict:
    """Per-session `--settings` override (never saved to disk by `agy`). Forces plan routing,
    disables AI credit overages, pins `agentMode` out of `auto`, and denies local/network tools."""
    return {
        "agentMode": "",
        "toolPermission": "request-review" if research else "strict",
        "allowNonWorkspaceAccess": False,
        "useG1Credits": False,
        "modelProvider": "",
        "disableSlashCommands": True,
        "permissions": {"deny": list(_DENIED_ACTIONS)},
    }


def plan_model_problem(model: str) -> str | None:
    """Why `model` isn't one Jobcu uses on a Gemini plan, or None."""
    name = model.strip().lower()
    base = _EFFORT_SUFFIX.sub("", name)
    if (not name or "orchestrator" in name or not _GEMINI_SLUG.fullmatch(name)
            or not _GEMINI_SLUG.fullmatch(base)):
        return MSG_MODEL
    return None


def has_effort_suffix(model: str) -> bool:
    """Whether `model` already ends in an explicit Antigravity effort slug (`-low`, `-xhigh`)."""
    return bool(_EFFORT_SUFFIX.search(model.strip()))


def parse_models(text: str) -> dict[str, str]:
    """Read `agy models` lines into `{base_slug: display_label}` for single Gemini models,
    collapsing `-low`/`-medium`/`-high`/`-xhigh`/`-max` variants onto one base model so Jobcu's
    own reasoning-effort setting controls each step."""
    found: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = _clean_terminal_line(raw)
        if not line:
            continue
        parts = line.split(None, 1)
        slug = parts[0].strip().lower()
        if plan_model_problem(slug) is not None:
            continue
        base = _EFFORT_SUFFIX.sub("", slug)
        raw_label = parts[1].strip() if len(parts) > 1 else slug
        label = _LABEL_EFFORT.sub("", raw_label).strip() or base
        found.setdefault(base, label)
    ordered = {slug: found[slug] for slug in _PREFERRED_ORDER if slug in found}
    for slug, label in found.items():
        ordered.setdefault(slug, label)
    return ordered


def version_of(text: str) -> tuple[int, int, int] | None:
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", _clean_terminal_line(text or ""))
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def parse_iso_timestamp(value: object, now: float) -> float | None:
    """Parse an ISO-8601 reset timestamp into a future epoch second, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    seconds = moment.timestamp()
    return seconds if seconds > now else None


def until_text(when: float | None, now: float) -> str:
    """The words " until 15:45" in this computer's time, with the weekday when it isn't today."""
    if when is None:
        return ""
    moment, today = datetime.fromtimestamp(when), datetime.fromtimestamp(now)
    shown = moment.strftime("%H:%M") if moment.date() == today.date() else moment.strftime(
        "%a %H:%M")
    return f" until {shown}"


def pause(message: str, reset_at: float | None, now: float, detail: str = "") -> AIPlanLimit:
    """Hold back every Gemini plan run in this process until `reset_at` (an hour when Antigravity
    didn't say when), and return the matching `AIPlanLimit`."""
    global _paused
    when = reset_at if (reset_at is not None and reset_at > now) else None
    text = message.format(until=until_text(when, now))
    with _pause_lock:
        _paused = (when or now + 3600, text)
    log.warning("Gemini plan paused: %s", text)
    return AIPlanLimit(text, detail[:400], manage_url=USAGE_PAGE)


def paused_until(now: float) -> tuple[float, str] | None:
    global _paused
    with _pause_lock:
        if _paused is not None and _paused[0] <= now:
            _paused = None
        return _paused


def user_overage_enabled(config_path: Path | None = None) -> bool:
    """Whether the person's own `agy` settings have `useG1Credits` enabled (read-only; never
    reads credentials). Jobcu still overrides it to `false` for every run via `--settings`."""
    path = config_path or (Path.home() / ".gemini" / "antigravity-cli" / "settings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(data.get("useG1Credits")) if isinstance(data, dict) else False


def parse_login_status(stdout: str, stderr: str, exit_code: int) -> tuple[bool, str | None, str]:
    """Read `agy login --status` -> `(signed_in, email, method_label)`."""
    combined = "\n".join(
        cleaned for line in (stdout + "\n" + stderr).splitlines()
        if (cleaned := _clean_terminal_line(line))
    )
    lower = combined.lower()
    if exit_code != 0 and "signed in" not in lower:
        return False, None, "none"
    if any(phrase in lower for phrase in ("not signed in", "not logged in", "signed out")):
        return False, None, "none"
    matched = _SIGNED_IN_LINE.search(combined)
    if matched:
        return True, matched.group(1).strip() or None, matched.group(2).strip()
    if "gemini api key" in lower or "gemini_api_key" in lower:
        return True, None, "a Gemini API key"
    if "adc" in lower or "application default" in lower:
        return True, None, "Application Default Credentials"
    if "pay as you go" in lower:
        return True, None, "Google Cloud Pay As You Go"
    if "enterprise" in lower or "google cloud" in lower or "sso" in lower:
        return True, None, "a Google Cloud or enterprise account"
    if exit_code == 0 and "signed in" in lower:
        return True, None, "an unrecognised sign-in"
    return False, None, "none"


def _is_personal_oauth(method: str) -> bool:
    return method.strip().lower() == "google oauth"


def parse_usage_payload(payload: object) -> tuple[list[dict] | None, list[dict]]:
    """Parse `agy usage --json` -> `(display_meters, raw_gemini_buckets)`.

    Each display meter uses the same `percent` = `% used` shape as `claude_code.py` so Settings
    and search-log meters match. Returns `(None, [])` if the payload has no personal quota data.
    """
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        return None, []
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return None, []
    gemini_buckets: list[dict] = []
    any_bucket = False
    for group in groups:
        if not isinstance(group, dict):
            continue
        buckets = [b for b in (group.get("buckets") or []) if isinstance(b, dict)
                   and isinstance(b.get("remaining_fraction"), (int, float))
                   and not isinstance(b.get("remaining_fraction"), bool)]
        if not buckets:
            continue
        any_bucket = True
        name = str(group.get("name") or "").lower()
        if "gemini" in name or any("gemini" in str(b.get("id") or "").lower() for b in buckets):
            gemini_buckets.extend(buckets)
    if not any_bucket:
        return None, []
    rows = []
    for bucket in gemini_buckets:
        remaining = max(0.0, min(1.0, float(bucket["remaining_fraction"])))
        used_percent = 100 - round(remaining * 100)
        window = str(bucket.get("window") or "").lower()
        label = {"5h": "this 5-hour window", "weekly": "this week"}.get(
            window, str(bucket.get("name") or bucket.get("id") or "quota").strip())
        reset = _valid_reset_iso(bucket.get("reset_time"))
        rows.append({"label": label, "percent": used_percent,
                     "remaining_percent": 100 - used_percent, "resets_at": reset})
    rows.sort(key=lambda row: (0 if "5-hour" in row["label"] else 1 if row["label"] == "this week"
                               else 2, row["label"]))
    return (rows or None), gemini_buckets


def _exhausted_reset_time(buckets: list[dict], now: float) -> float | None:
    """When all currently exhausted Gemini buckets will have refreshed, or None."""
    resets = []
    for bucket in buckets:
        remaining = bucket.get("remaining_fraction")
        if (isinstance(remaining, (int, float)) and not isinstance(remaining, bool)
                and remaining <= 0):
            when = parse_iso_timestamp(bucket.get("reset_time"), now)
            if when is not None:
                resets.append(when)
    return max(resets) if resets else None


def parse_search_output(output: object) -> list[tuple[str, str]]:
    """Extract `(url, title)` pairs from a `search_web` `tool_info.output` payload when present.
    `agy` 1.5.31 omits `tool_info.output` for `search_web`; this stays ready for releases or
    environments that include it."""
    if not output:
        return []
    pages: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(url: object, title: object = "") -> None:
        if not isinstance(url, str):
            return
        cleaned = url.strip().rstrip(".,;:")
        if not cleaned.startswith(("https://", "http://")) or cleaned in seen:
            return
        try:
            if not urlsplit(cleaned).hostname:
                return
        except ValueError:
            return
        seen.add(cleaned)
        pages.append((cleaned, str(title or "").strip()))

    if isinstance(output, str):
        for title, url in _MARKDOWN_LINK.findall(output):
            add(url, title)
        for url in _BARE_URL.findall(output):
            add(url)
    elif isinstance(output, dict):
        for key in ("results", "sources", "items", "pages"):
            items = output.get(key)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        add(item.get("url") or item.get("uri"), item.get("title") or "")
    elif isinstance(output, list):
        for item in output:
            if isinstance(item, dict):
                add(item.get("url") or item.get("uri"), item.get("title") or "")
    return pages


class AntigravityCLI:
    """The Antigravity CLI on this computer: check readiness without spending tokens, list Gemini
    models, and run one sandboxed headless task at a time."""

    def __init__(self, command: list[str] | None = None, *,
                 now: Callable[[], float] = time.time,
                 config_path: Path | None = None) -> None:
        self._command = command  # tests run a fictional `agy`
        self.now = now
        self._config_path = config_path

    def _found(self) -> tuple[list[str] | None, bool]:
        return (self._command, False) if self._command is not None else find_agy()

    # -- is it ready? --------------------------------------------------------------------------

    def status(self, *, refresh: bool = False) -> dict:
        """What Settings shows, from a check at most STATUS_SECONDS old. Never a credential."""
        global _status
        with _status_lock:
            if not refresh and _status is not None and self.now() - _status[0] < STATUS_SECONDS:
                return dict(_status[1])
        checked = self.check()
        with _status_lock:
            _status = (self.now(), checked)
        return dict(checked)

    @staticmethod
    def cached_status() -> dict:
        """The last check, without starting `agy` (Settings loads often)."""
        with _status_lock:
            return _blank_status() if _status is None else dict(_status[1])

    def problem(self) -> str | None:
        """What the person still has to do before Jobcu can use their plan, or None. A problem
        is re-checked immediately in case they just installed `agy` or signed in."""
        status = self.status()
        return self.status(refresh=True)["problem"] if status["problem"] else None

    def check(self) -> dict:
        """Ask `agy` its version, sign-in method and personal quota meters, with zero AI calls."""
        status = {**_blank_status(), "checked": True,
                  "checked_at": datetime.now(UTC).isoformat(timespec="seconds")}
        command, shim = self._found()
        if command is None:
            status["problem"] = MSG_SHIM if shim else MSG_NOT_FOUND
            return status
        status["sign_in_command"] = terminal_command(command, "login")
        try:
            ver_reply = self._ask(command, ["--version"], with_settings=False)
            version = version_of(ver_reply.stdout) or version_of(ver_reply.stderr)
            if version is None:
                raise OSError(f"no version in {ver_reply.stdout[:80]!r} {ver_reply.stderr[:200]!r}")
            status.update(installed=True, version=".".join(map(str, version)))
            if version < MIN_VERSION:
                status["problem"] = for_this_computer(
                    MSG_TOO_OLD.format(version=status["version"]), command)
                return status
            login_reply = self._ask(command, ["login", "--status"])
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Antigravity CLI check failed: %s", str(exc)[:300])
            status["problem"] = for_this_computer(MSG_WONT_RUN, command)
            return status

        signed_in, email, method = parse_login_status(
            login_reply.stdout, login_reply.stderr, login_reply.returncode)
        status["signed_in"] = signed_in
        status["email"] = email
        if not signed_in:
            status["problem"] = for_this_computer(MSG_SIGN_IN, command)
            return status
        if not _is_personal_oauth(method):
            status["problem"] = for_this_computer(MSG_PAID_SIGN_IN.format(how=method), command)
            return status

        meters, _buckets, usage_error = self._read_usage(command)
        if meters is None:
            lower = (usage_error or "").lower()
            if any(word in lower for word in ("api key", "pay as you go", "enterprise")):
                status["problem"] = for_this_computer(
                    MSG_PAID_SIGN_IN.format(how="a paid API key or cloud account"), command)
            else:
                status["problem"] = for_this_computer(MSG_NO_QUOTA, command)
            return status

        status["ready"] = True
        status["usage"] = meters
        status["extra_usage"] = user_overage_enabled(self._config_path)
        held = paused_until(self.now())
        status["paused"] = held[1] if held else None
        return status

    def list_models(self) -> dict[str, str]:
        """Ask `agy models` which Gemini models the signed-in account can use (no AI call)."""
        command, shim = self._found()
        if command is None:
            raise AIAuthError(MSG_SHIM if shim else MSG_NOT_FOUND)
        try:
            reply = self._ask(command, ["models"])
        except (OSError, subprocess.SubprocessError) as exc:
            raise AIUnavailable(MSG_WONT_RUN, str(exc)[:300]) from exc
        if reply.returncode != 0:
            combined = f"{reply.stdout}\n{reply.stderr}".lower()
            if any(word in combined for word in ("not signed in", "authentication", "login")):
                raise AIAuthError(for_this_computer(MSG_SIGN_IN_AGAIN, command), combined[:300])
            raise AIUnavailable("Couldn't read the model list from Antigravity CLI.",
                                reply.stderr.strip()[:300])
        return parse_models(reply.stdout) or dict(PLAN_MODELS)

    def refresh_quota_reset(self) -> float | None:
        """Read `agy usage --json` (0 tokens) after a limit error to find the exact reset time."""
        command, _ = self._found()
        if command is None:
            return None
        _meters, buckets, _err = self._read_usage(command)
        return _exhausted_reset_time(buckets, self.now())

    def _read_usage(self, command: list[str]) -> tuple[list[dict] | None, list[dict], str]:
        try:
            reply = self._ask(command, ["usage", "--json"])
        except (OSError, subprocess.SubprocessError) as exc:
            log.info("Antigravity usage not read: %s", str(exc)[:200])
            return None, [], str(exc)
        payload = next((item for line in reversed(reply.stdout.splitlines())
                        if (item := _event(_clean_terminal_line(line))) is not None), None)
        if reply.returncode != 0 or payload is None:
            detail = (reply.stderr or reply.stdout or "").strip()[:300]
            return None, [], detail
        meters, buckets = parse_usage_payload(payload)
        return meters, buckets, str(payload.get("error") or "")

    def _ask(self, command: list[str], args: list[str], *,
             with_settings: bool = True) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory(prefix="jobcu-agy-",
                                         ignore_cleanup_errors=True) as folder:
            full = list(command)
            if with_settings:
                settings_file = Path(folder) / "settings.json"
                settings_file.write_text(json.dumps(session_settings()), encoding="utf-8")
                full += ["--settings", str(settings_file)]
            full += args
            return subprocess.run(
                full, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=CHECK_SECONDS,
                cwd=folder, env=plan_environment(), **_quiet(),
            )

    def _clean_conversation(self, command: list[str], settings_file: Path,
                            conversation_id: str | None) -> None:
        """Delete the single saved conversation Jobcu created so searches never clutter history."""
        if not conversation_id or not _CONVERSATION_ID.fullmatch(conversation_id):
            return
        try:
            subprocess.run(
                [*command, "--settings", str(settings_file),
                 "conversations", "clean", "--yes", conversation_id],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=CLEAN_SECONDS,
                cwd=settings_file.parent, env=plan_environment(), **_quiet(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("Could not delete Antigravity conversation %s: %s",
                      conversation_id, str(exc)[:200])

    # -- one run -------------------------------------------------------------------------------

    def run(self, args: list[str], *, prompt: str, research: bool = False,
            schema: dict | None = None,
            checkpoint: Callable[[], None] = lambda: None) -> RunReport:
        """Run one headless task in `agy`, one at a time, and stream its NDJSON report."""
        while not _run_lock.acquire(timeout=0.25):
            checkpoint()
        try:
            return self._run_locked(args, prompt=prompt, research=research, schema=schema,
                                    checkpoint=checkpoint)
        finally:
            _run_lock.release()

    def _run_locked(self, args: list[str], *, prompt: str, research: bool,
                    schema: dict | None, checkpoint: Callable[[], None]) -> RunReport:
        checkpoint()
        held = paused_until(self.now())
        if held is not None:
            raise AIPlanLimit(held[1], "paused", manage_url=USAGE_PAGE)
        command, shim = self._found()
        if command is None:
            raise AIAuthError(MSG_SHIM if shim else MSG_NOT_FOUND)
        with tempfile.TemporaryDirectory(prefix="jobcu-agy-",
                                         ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            work = root / "work"
            work.mkdir()
            settings_file = root / "settings.json"
            settings_file.write_text(json.dumps(session_settings(research=research)),
                                     encoding="utf-8")
            full = [
                *command,
                "--input-format", "stream-json",
                "--output-format", "stream-json",
                "--settings", str(settings_file),
                "--disable-slash-commands",
                "--sandbox",
                "--print-timeout", f"{TASK_SECONDS}s",
                *args,
            ]
            if schema is not None:
                schema_file = root / "schema.json"
                schema_file.write_text(json.dumps(schema, ensure_ascii=False,
                                                  separators=(",", ":")), encoding="utf-8")
                full += ["--json-schema", str(schema_file)]
            payload = (json.dumps({"event": "user", "message": {"content": prompt}},
                                  ensure_ascii=False) + "\n").encode("utf-8")
            try:
                process = subprocess.Popen(
                    full, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    cwd=work, env=plan_environment(), **_quiet(),
                )
            except OSError as exc:
                raise AIAuthError(for_this_computer(MSG_WONT_RUN, command),
                                  str(exc)[:300]) from exc
            report = RunReport()
            try:
                self._read(process, payload, report, research=research, checkpoint=checkpoint)
            finally:
                self._clean_conversation(command, settings_file, report.conversation_id)
            return report

    def _read(self, process: subprocess.Popen, payload: bytes, report: RunReport, *,
              research: bool, checkpoint: Callable[[], None]) -> None:
        lines: queue.Queue = queue.Queue()
        errors: list[str] = []

        def feed() -> None:
            try:
                assert process.stdin is not None
                process.stdin.write(payload)
                process.stdin.flush()
            except OSError:
                pass
            finally:
                try:
                    if process.stdin is not None:
                        process.stdin.close()
                except OSError:
                    pass

        def read_answers() -> None:
            assert process.stdout is not None
            for raw in process.stdout:
                lines.put(raw)
            lines.put(None)

        def read_errors() -> None:
            assert process.stderr is not None
            for raw in process.stderr:
                errors.append(raw.decode("utf-8", "replace"))
                del errors[:-40]

        threads = [threading.Thread(target=work, daemon=True, name="antigravity-cli")
                   for work in (feed, read_answers, read_errors)]
        for thread in threads:
            thread.start()
        started = heard = checked = time.monotonic()
        idle_limit = IDLE_SECONDS if research else STRUCTURED_IDLE_SECONDS
        try:
            while True:
                try:
                    raw = lines.get(timeout=0.25)
                except queue.Empty:
                    raw = b""
                now = time.monotonic()
                if now - checked >= 0.5:
                    checked = now
                    checkpoint()
                if raw is None:
                    break
                if not raw:
                    if now - heard > idle_limit or now - started > TASK_SECONDS:
                        raise AIUnavailable(MSG_TIMEOUT, f"no answer after {now - started:.0f} s")
                    continue
                heard = now
                event = _event(raw)
                if event is not None:
                    self._take(report, event, research=research)
            try:
                report.exit_code = process.wait(timeout=EXIT_SECONDS)
            except subprocess.TimeoutExpired:
                _end(process)
                report.exit_code = process.returncode
        except BaseException:
            _end(process)
            raise
        finally:
            for thread in threads:
                thread.join(timeout=5)
            report.stderr = "".join(errors)[-STDERR_CHARS:]

    def _take(self, report: RunReport, event: dict, *, research: bool) -> None:
        kind = event.get("event")
        if kind == "init":
            conv_id = event.get("conversation_id")
            if isinstance(conv_id, str) and conv_id.strip():
                report.conversation_id = conv_id.strip()
            init = event.get("init")
            if isinstance(init, dict):
                report.init = init
                mode = str(init.get("permission_mode") or "").strip().lower()
                allowed_modes = {"request-review", "strict"} if research else {"strict"}
                if mode in _UNSAFE_PERMISSION_MODES or mode not in allowed_modes:
                    raise AIAuthError(MSG_PERMISSIONS, f"permission_mode={mode!r}")
        elif kind == "step_update":
            step = event.get("step_update")
            if not isinstance(step, dict):
                return
            if step.get("step_type") != "tool" or step.get("state") != "DONE":
                return
            info = step.get("tool_info")
            info = info if isinstance(info, dict) else {}
            name = str(step.get("tool_name") or info.get("name") or "")
            params = info.get("parameters")
            params = params if isinstance(params, dict) else {}
            if name == "search_web" and not info.get("error"):
                query = str(params.get("query") or "")
                report.searches.append(SearchCall(query, parse_search_output(info.get("output"))))
            elif name == "read_url_content" and not info.get("error"):
                url = params.get("url") or params.get("Url")
                if isinstance(url, str) and url.startswith(("https://", "http://")):
                    report.fetched.append(url.strip())
        elif kind == "result":
            result = event.get("result")
            if isinstance(result, dict):
                report.result = result
                conv_id = result.get("conversation_id")
                if isinstance(conv_id, str) and conv_id.strip() and not report.conversation_id:
                    report.conversation_id = conv_id.strip()


def _blank_status() -> dict:
    return {
        "checked": False, "checked_at": None, "installed": False, "version": None,
        "signed_in": False, "ready": False, "email": None, "problem": None,
        "usage": None, "extra_usage": False, "paused": None,
        "usage_page": USAGE_PAGE, "install_page": INSTALL_PAGE, "help_page": HELP_PAGE,
        "sign_in_command": SIGN_IN_COMMAND,
    }


def _clean_terminal_line(text: str) -> str:
    """Strip carriage-return spinner frames and ANSI escape codes from one line."""
    without_spinner = text.rsplit("\r", 1)[-1]
    return _ANSI.sub("", without_spinner).strip()


def _valid_reset_iso(value: object) -> str | None:
    """Drop empty or Unix-epoch placeholder reset timestamps."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.startswith("1970-01-01"):
        return None
    return text


def _event(raw: bytes | str) -> dict | None:
    try:
        event = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    return event if isinstance(event, dict) else None


def _quiet() -> dict:
    """Runs from a window-less Jobcu open no console window on Windows."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _end(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
