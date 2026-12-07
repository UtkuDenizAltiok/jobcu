"""The person's own Claude Code on this computer, which lets Jobcu's AI requests run on their
Claude plan instead of a paid API key.

Anthropic lets no app offer a Claude sign-in of its own or route requests through a plan's
credentials, but it doesn't prevent "an end user from signing in to the unmodified Claude Code
binary with their own Claude subscription", also where another program runs Claude Code, and
`claude -p` signed in with a plan draws from that plan's limits ("Legal and compliance",
code.claude.com/docs/en/legal-and-compliance, and the help article "Use the Claude Agent SDK
with your Claude plan", both read 2026-12-02 and again 2026-12-06). So Jobcu:

- runs the person's own installed, unmodified `claude`, found on the PATH or where Anthropic's
  installer puts it. It never installs, changes or ships Claude Code, never reads its sign-in,
  and the person signs in through Claude Code's own flow (`claude auth login`), never in Jobcu;
- uses the plan and nothing else. A sign-in that bills money (a Console API key, a key script, a
  cloud provider) is refused. Every run gets an environment without API keys, gateways or
  provider switches, and its own report must say that no API key is in use. Fast mode stays off
  (it always bills usage credits), and Fable models are never used: on some plans they bill usage
  credits, which `claude -p` does without asking ("Fable and usage credits", read 2026-12-06);
- stops before anything is paid. At the plan's usage limit it waits for the reset. When the plan
  is close to its limit and the account's extra usage (usage credits) is on, it pauses until the
  reset rather than let Claude bill credits past the plan;
- gives each run a clean task: an empty folder, Jobcu's instructions in place of Claude Code's
  own, none of the person's settings, hooks, memory files, MCP servers, connectors or skills, no
  tools for structured answers and only web search and web fetch for research, nothing saved to
  Claude Code's history, and the prompt through standard input (Windows limits command lines).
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

from jobcu.ai.base import (
    AIAuthError,
    AIBadRequest,
    AIModelNotFound,
    AIPlanLimit,
    AIUnavailable,
)

log = logging.getLogger(__name__)

USAGE_PAGE = "https://claude.ai/settings/usage"
INSTALL_PAGE = "https://code.claude.com/docs/en/setup"
HELP_PAGE = "https://code.claude.com/docs/en/authentication"
SIGN_IN_COMMAND = "claude auth login"

# Every feature Jobcu relies on: `--json-schema` checked at start (2.1.205), Haiku 5.5 (2.1.293),
# and on a plan-limit warning whether extra usage is on (2.1.295).
MIN_VERSION = (2, 1, 295)
# Models a Claude plan's own limits include, as Claude Code names them on Anthropic's API
# ("Model aliases", read 2026-12-06), with the names the model list shows.
PLAN_MODELS = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
}
# Sign-ins that use a Claude plan (`claude auth status`): a claude.ai login, or the plan's own
# long-lived token from `claude setup-token` that the person set for Claude Code themselves.
PLAN_SIGN_INS = frozenset({"claude.ai", "oauth_token"})
PAID_SIGN_INS = {"api_key": "a Claude Console account or API key",
                 "api_key_helper": "an API key script",
                 "third_party": "a cloud provider"}

CHECK_SECONDS = 20  # `--version`, `auth status` and `/usage` answer in a second or two
STATUS_SECONDS = 300  # a check is used again for five minutes
# A run that sends nothing for this long is stuck; streamed partial messages keep it busy while
# Claude writes. TASK_SECONDS bounds any run; Stop ends one at once.
IDLE_SECONDS = 360
TASK_SECONDS = 20 * 60
EXIT_SECONDS = 30
STDERR_CHARS = 4000
WINDOWS_COMMAND_LINE = 32_000  # CreateProcess takes at most 32,767 characters

# The same for every run: none of the person's settings files (their hooks, keys, API key
# script, model, fast mode), only the MCP servers named here (none), no skills or commands,
# nothing kept in Claude Code's history, and any tool not allowed is refused, never asked about.
TASK_FLAGS = ("--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
              "--no-session-persistence", "--permission-mode", "dontAsk")

# Variables Claude Code reads for keys, gateways, providers, models and behaviour, and those of a
# Claude session Jobcu may itself run inside, are not passed on: each run gets only what follows.
# Kept: where the person's Claude Code keeps its sign-in and files, their plan's own token, and
# what their computer needs to reach Anthropic (certificates, Git Bash on Windows).
KEPT = frozenset({"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH",
                  "CLAUDE_CODE_TMPDIR", "CLAUDE_CODE_CLIENT_CERT", "CLAUDE_CODE_CLIENT_KEY",
                  "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE"})
RUN_SETTINGS = {
    "DISABLE_AUTOUPDATER": "1",  # never replaced by an update in the middle of a search
    "CLAUDE_CODE_DISABLE_FAST_MODE": "1",  # fast mode always bills usage credits
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",  # none of the person's memory files
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",  # no claude.ai connectors
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
}

MSG_NOT_FOUND = ("Jobcu couldn't find Claude Code on this computer. Install it with Anthropic's "
                 "installer, sign in with your Claude account, then choose \"Check again\".")
MSG_SHIM = ("Jobcu found Claude Code installed through npm, which it can't run safely on "
            "Windows. Please install Claude Code with Anthropic's installer, then choose "
            "\"Check again\".")
MSG_TOO_OLD = ("Your Claude Code (version {version}) is too old for Jobcu. In a terminal, run "
               "\"claude update\", then choose \"Check again\".")
MSG_WONT_RUN = ("Jobcu couldn't run Claude Code on this computer. Check that it works in a "
                "terminal (\"claude --version\"), then choose \"Check again\".")
MSG_SIGN_IN = (f"Claude Code isn't signed in. In a terminal, run \"{SIGN_IN_COMMAND}\" and sign "
               "in with your Claude account, then choose \"Check again\".")
MSG_PAID_SIGN_IN = ("Claude Code on this computer is set up to pay per use ({how}), not to use a "
                    f"Claude plan. Jobcu only uses your plan: in a terminal, run "
                    f"\"{SIGN_IN_COMMAND}\" and sign in with your Claude account.")
MSG_SIGN_IN_AGAIN = (f"Your Claude sign-in in Claude Code has ended. In a terminal, run "
                     f"\"{SIGN_IN_COMMAND}\" to sign in again, then continue the search.")
MSG_PAID_KEY = ("Claude Code was about to use an API key, which costs money, instead of your "
                f"Claude plan, so Jobcu stopped it. In a terminal, run \"{SIGN_IN_COMMAND}\" "
                "and sign in with your Claude account.")
MSG_FAST_MODE = ("Claude Code had fast mode on, which always costs usage credits, so Jobcu "
                 "stopped it. Jobcu never uses fast mode on your plan.")
MSG_MODEL = ("On a Claude plan Jobcu uses Claude Opus, Sonnet or Haiku: please pick one from the "
             "model list. Fable models can bill paid usage credits on a plan, so Jobcu doesn't "
             "use them.")
MSG_LIMIT = ("Your Claude plan's usage limit is reached{until}. Jobcu keeps what it found and "
             "continues by itself once your plan allows requests again. You can see your plan's "
             "usage in Claude's settings.")
MSG_EXTRA_USAGE = ("Your Claude plan is close to its usage limit and extra usage (paid usage "
                   "credits) is on in your Claude account, so going on could cost money. Jobcu "
                   "stopped before that{until} and continues by itself once your plan's limit "
                   "resets. To use your whole plan, turn extra usage off in Claude's settings.")
MSG_EXTRA_USED = ("Claude began counting a request as extra usage (paid usage credits), so "
                  "Jobcu stopped{until}. It continues by itself once your plan's limit resets. "
                  "Turn extra usage off in Claude's settings to make sure it never costs money.")
MSG_TIMEOUT = "Claude Code took too long to answer, so Jobcu stopped that request."
MSG_TOO_LONG = "This request is too long for Claude Code on Windows."


@dataclass
class RunReport:
    """What one Claude Code run reported, read from its stream as it came."""

    init: dict | None = None
    result: dict | None = None
    error_code: str | None = None  # the assistant message's `error` (Claude Code's own code)
    rate_limit: dict | None = None  # the last `rate_limit_event`'s information
    tools: dict[str, str] = field(default_factory=dict)  # tool call ID -> tool name
    searches: list["SearchCall"] = field(default_factory=list)
    fetched: list[str] = field(default_factory=list)  # pages web fetch read
    stderr: str = ""
    exit_code: int | None = None


@dataclass
class SearchCall:
    """One web search Claude ran: the pages it returned and the queries behind it (one call can
    send several; Claude Code says how many where it knows)."""

    pages: list[tuple[str, str]]  # (url, title)
    queries: int | None = None


# One check is shared by everything in this process for STATUS_SECONDS (Settings, setup checks
# and searches ask often; each check starts Claude Code two or three times).
_status_lock = threading.Lock()
_status: tuple[float, dict] | None = None
# While the plan is near its limit with extra usage on, or at its limit: until when, and why.
_pause_lock = threading.Lock()
_paused: tuple[float, str] | None = None


def find_claude() -> tuple[list[str] | None, bool]:
    """The command that runs the person's own Claude Code, and whether only an npm shim was found
    (Windows runs those through cmd.exe, which can change Jobcu's arguments)."""
    home = Path.home()
    windows = os.name == "nt"
    names = ("claude.exe", "claude") if windows else ("claude",)
    candidates = [found] if (found := shutil.which("claude")) else []
    candidates += [str(home / ".local" / "bin" / name) for name in names]
    if not windows:
        candidates += ["/opt/homebrew/bin/claude", "/usr/local/bin/claude",
                       str(home / ".claude" / "local" / "claude")]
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
    """Whether a terminal runs this Claude Code when the person types "claude"."""
    found = shutil.which("claude")
    try:
        return bool(found) and Path(found).resolve() == Path(command[0]).resolve()
    except OSError:
        return False


def terminal_command(command: list[str] | None, args: str, *, home: str | None = None,
                     windows: bool | None = None) -> str:
    """What to type in a terminal to run this Claude Code with `args`: "claude <args>" when a
    terminal finds it by its name, else its full path. Anthropic's installer puts Claude Code in
    ~/.local/bin, which a Mac's terminal doesn't search until its PATH is set up, so the short
    command only answers "command not found" there."""
    if not command or on_terminal_path(command):
        return f"claude {args}"
    if windows is None:
        windows = os.name == "nt"
    if windows:  # PowerShell needs "&" to run a quoted path; cmd and PowerShell run a plain one
        path = command[0]
        return f'& "{path}" {args}' if " " in path else f"{path} {args}"
    path, home_dir = PurePosixPath(command[0]), PurePosixPath(home or Path.home())
    shown = f"~/{path.relative_to(home_dir)}" if path.is_relative_to(home_dir) else str(path)
    if " " in shown:
        shown = shlex.quote(str(path))  # "~" isn't expanded inside quotes
    return f"{shown} {args}"


def for_this_computer(message: str, command: list[str] | None) -> str:
    """A message that names terminal commands, with the ones a terminal here can run."""
    for args in ("auth login", "update", "--version"):
        message = message.replace(f'"claude {args}"', f'"{terminal_command(command, args)}"')
    return message


def plan_environment(folder: Path, extra: Mapping[str, str] | None = None,
                     base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of a run: this computer's own, without anything that would make Claude
    Code bill a key, use another provider or address, or behave as the person set it up for
    themselves; with Jobcu's own run settings.

    Anthropic profiles (`ant auth login`, workload federation) are looked up in an empty folder
    inside the run's own `folder`: Claude Code prefers some of them to a claude.ai login, and
    falls back to the others when that login has ended, billing their Console organisation."""
    environment = {name: value for name, value in (os.environ if base is None else base).items()
                   if not name.upper().startswith(("ANTHROPIC", "CLAUDE"))
                   or name.upper() in KEPT}
    profiles = folder / "no-anthropic-profiles"
    profiles.mkdir(exist_ok=True)
    environment.update(RUN_SETTINGS, ANTHROPIC_CONFIG_DIR=str(profiles))
    environment.update(extra or {})
    return environment


def plan_model_problem(model: str) -> str | None:
    """Why `model` isn't one Jobcu uses on a Claude plan, or None."""
    name = model.strip().lower()
    if name in {"opus", "sonnet", "haiku"} or re.fullmatch(
            r"claude-(?:opus|sonnet|haiku)-[0-9][a-z0-9.-]*", name):
        return None
    return MSG_MODEL


def version_of(text: str) -> tuple[int, int, int] | None:
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def reset_time(info: Mapping | None, now: float) -> float | None:
    """When a rate limit resets (`resetsAt`: seconds, or milliseconds from some versions)."""
    value = (info or {}).get("resetsAt")
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    seconds = value / 1000 if value > 1e12 else float(value)
    return seconds if seconds > now else None


def until_text(when: float | None, now: float) -> str:
    """The words " until 15:45" in this computer's time, with the weekday when it isn't
    today."""
    if when is None:
        return ""
    moment, today = datetime.fromtimestamp(when), datetime.fromtimestamp(now)
    shown = moment.strftime("%H:%M") if moment.date() == today.date() else moment.strftime(
        "%a %H:%M")
    return f" until {shown}"


def pause(message: str, info: Mapping | None, now: float) -> AIPlanLimit:
    """Hold back every Claude run of this process until the limit resets (an hour when Claude
    didn't say when), and the error that says so."""
    global _paused
    when = reset_time(info, now)
    text = message.format(until=until_text(when, now))
    with _pause_lock:
        _paused = ((when or now + 3600), text)
    log.warning("Claude plan paused: %s", text)
    return AIPlanLimit(text, json.dumps(dict(info or {}))[:400], manage_url=USAGE_PAGE)


def paused_until(now: float) -> tuple[float, str] | None:
    global _paused
    with _pause_lock:
        if _paused is not None and _paused[0] <= now:
            _paused = None
        return _paused


class ClaudeCode:
    """The Claude Code on this computer: is it there, signed in with a plan, and ready; and one
    run of a task in it."""

    def __init__(self, command: list[str] | None = None, *,
                 now: Callable[[], float] = time.time) -> None:
        self._command = command  # tests run a fictional Claude Code
        self.now = now

    def _found(self) -> tuple[list[str] | None, bool]:
        return (self._command, False) if self._command is not None else find_claude()

    # -- is it ready? --------------------------------------------------------------------------

    def status(self, *, refresh: bool = False) -> dict:
        """What Settings shows, from a check at most STATUS_SECONDS old. Never a token."""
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
        """The last check, without starting Claude Code (Settings loads often); before the
        first check, `checked` is False and the page asks for one."""
        with _status_lock:
            return _blank_status() if _status is None else dict(_status[1])

    def problem(self) -> str | None:
        """What the person still has to do before Jobcu can use their plan, or None. A problem
        is checked again: the person may have just installed Claude Code or signed in."""
        status = self.status()
        return self.status(refresh=True)["problem"] if status["problem"] else None

    def check(self) -> dict:
        """Ask Claude Code what it is and how it is signed in, without any AI request."""
        status = {**_blank_status(), "checked": True,
                  "checked_at": datetime.now(UTC).isoformat(timespec="seconds")}
        command, shim = self._found()
        if command is None:
            status["problem"] = MSG_SHIM if shim else MSG_NOT_FOUND
            return status
        status["sign_in_command"] = terminal_command(command, "auth login")
        try:
            answer = self._ask(command, ["--version"])
            version = version_of(answer.stdout)
            if version is None:
                raise OSError(f"no version in {answer.stdout[:80]!r} {answer.stderr[:200]!r}")
            status.update(installed=True, version=".".join(map(str, version)))
            if version < MIN_VERSION:
                status["problem"] = for_this_computer(
                    MSG_TOO_OLD.format(version=status["version"]), command)
                return status
            sign_in = json.loads(self._ask(command, ["auth", "status"]).stdout or "{}")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            log.warning("Claude Code check failed: %s", str(exc)[:300])
            status["problem"] = for_this_computer(MSG_WONT_RUN, command)
            return status
        method = str(sign_in.get("authMethod") or "none")
        status["signed_in"] = bool(sign_in.get("loggedIn")) and method != "none"
        status["email"] = _text(sign_in.get("email"))
        status["organization"] = _text(sign_in.get("orgName") or sign_in.get("organization"))
        plan = _text(sign_in.get("subscriptionType"))
        status["plan"] = f"Claude {plan[:1].upper()}{plan[1:]}" if plan else None
        if not status["signed_in"]:
            status["problem"] = for_this_computer(MSG_SIGN_IN, command)
        elif method not in PLAN_SIGN_INS:
            status["problem"] = for_this_computer(
                MSG_PAID_SIGN_IN.format(how=PAID_SIGN_INS.get(method, method)), command)
        else:
            status["ready"] = True
            status["usage"], status["extra_usage"] = self._plan_usage(command)
        held = paused_until(self.now())
        status["paused"] = held[1] if held else None
        return status

    def _ask(self, command: list[str], args: list[str], *,
             stdin: str | None = None) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory(prefix="jobcu-claude-",
                                         ignore_cleanup_errors=True) as folder:
            return subprocess.run([*command, *args], input=stdin, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=CHECK_SECONDS,
                                  cwd=folder, env=plan_environment(Path(folder)), **_quiet())

    def _plan_usage(self, command: list[str]) -> tuple[list[dict] | None, bool | None]:
        """The plan's usage meters and whether extra usage is on, from Claude Code's `/usage`
        (no AI request), or (None, None) when it doesn't say."""
        try:
            answer = self._ask(command, ["-p", "--output-format", "stream-json", "--verbose",
                                         "--setting-sources", "", "--strict-mcp-config",
                                         "--no-session-persistence"], stdin="/usage")
        except (OSError, subprocess.SubprocessError) as exc:
            log.info("Claude plan usage not read: %s", str(exc)[:200])
            return None, None
        for line in answer.stdout.splitlines():
            event = _event(line)
            report = (event or {}).get("usage_report")
            if isinstance(report, dict):
                return _meters(report.get("rate_limits"))
        return None, None

    # -- one run -------------------------------------------------------------------------------

    def run(self, args: list[str], *, system: str, prompt: str,
            env: Mapping[str, str] | None = None,
            checkpoint: Callable[[], None] = lambda: None) -> RunReport:
        """Run one task in Claude Code and read its report as it streams. Stops it for Stop
        (`checkpoint` raising), when it is stuck, and the moment it would cost money."""
        held = paused_until(self.now())
        if held is not None:
            raise AIPlanLimit(held[1], "paused", manage_url=USAGE_PAGE)
        command, shim = self._found()
        if command is None:
            raise AIAuthError(MSG_SHIM if shim else MSG_NOT_FOUND)
        with tempfile.TemporaryDirectory(prefix="jobcu-claude-",
                                         ignore_cleanup_errors=True) as folder:
            instructions = Path(folder) / "instructions.txt"
            instructions.write_text(system, encoding="utf-8")
            work = Path(folder) / "work"  # an empty folder: nothing of the person's to read
            work.mkdir()
            full = [*command, "-p", "--output-format", "stream-json", "--verbose",
                    "--include-partial-messages", "--system-prompt-file", str(instructions),
                    *TASK_FLAGS, *args]
            if os.name == "nt" and len(subprocess.list2cmdline(full)) > WINDOWS_COMMAND_LINE:
                raise AIBadRequest(MSG_TOO_LONG)
            try:
                process = subprocess.Popen(full, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, cwd=work,
                                           env=plan_environment(Path(folder), env), **_quiet())
            except OSError as exc:
                raise AIAuthError(MSG_WONT_RUN, str(exc)[:300]) from exc
            return self._read(process, prompt, checkpoint)

    def _read(self, process: subprocess.Popen, prompt: str,
              checkpoint: Callable[[], None]) -> RunReport:
        report = RunReport()
        lines: queue.Queue = queue.Queue()
        errors: list[str] = []

        def feed() -> None:
            try:
                process.stdin.write(prompt.encode("utf-8"))
            except OSError:
                pass  # Claude Code ended before reading; its report says why
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass

        def read_answers() -> None:
            for raw in process.stdout:
                lines.put(raw)
            lines.put(None)

        def read_errors() -> None:
            for raw in process.stderr:
                errors.append(raw.decode("utf-8", "replace"))
                del errors[:-40]

        threads = [threading.Thread(target=work, daemon=True, name="claude-code")
                   for work in (feed, read_answers, read_errors)]
        for thread in threads:
            thread.start()
        started = heard = checked = time.monotonic()
        try:
            while True:
                try:
                    raw = lines.get(timeout=0.25)
                except queue.Empty:
                    raw = ""
                now = time.monotonic()
                if now - checked >= 0.5:
                    checked = now
                    checkpoint()  # Stop ends the run at once
                if raw is None:
                    break
                if not raw:
                    if now - heard > IDLE_SECONDS or now - started > TASK_SECONDS:
                        raise AIUnavailable(MSG_TIMEOUT, f"no answer after {now - started:.0f} s")
                    continue
                heard = now
                event = _event(raw)
                if event is not None:
                    self._take(report, event)
            try:
                report.exit_code = process.wait(timeout=EXIT_SECONDS)
            except subprocess.TimeoutExpired:  # the answer is complete; don't wait for the rest
                _end(process)
                report.exit_code = process.returncode
        except BaseException:
            _end(process)
            raise
        finally:
            for thread in threads:
                thread.join(timeout=5)
            report.stderr = "".join(errors)[-STDERR_CHARS:]
        return report

    def _take(self, report: RunReport, event: dict) -> None:
        """Read one event; stop the run the moment it shows a paid route."""
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            report.init = event
            if event.get("apiKeySource") != "none":
                raise AIAuthError(MSG_PAID_KEY, f"apiKeySource={event.get('apiKeySource')!r}")
            if event.get("fast_mode_state") == "on":
                raise AIAuthError(MSG_FAST_MODE, "fast_mode_state=on")
            if any(word in str(event.get("model") or "").lower() for word in ("fable", "mythos")):
                raise AIModelNotFound(MSG_MODEL, f"model={event.get('model')!r}")
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            info = info if isinstance(info, dict) else {}
            report.rate_limit = info
            # Undocumented fields some versions send: the request is billed past the plan.
            if info.get("isUsingOverage") is True or info.get("rateLimitType") == "overage":
                raise pause(MSG_EXTRA_USED, info, self.now())
            if info.get("status") == "allowed_warning" and info.get("overageEnabled") is not False:
                # This request is still within the plan; the next ones might not be.
                pause(MSG_EXTRA_USAGE, info, self.now())
        elif kind == "assistant":
            if event.get("error"):
                report.error_code = str(event["error"])
            for block in _content(event):
                if block.get("type") == "tool_use" and block.get("id"):
                    report.tools[str(block["id"])] = str(block.get("name") or "")
        elif kind == "user":
            _take_tool_result(report, event)
        elif kind == "result":
            report.result = event


def _take_tool_result(report: RunReport, event: dict) -> None:
    output = event.get("tool_use_result")
    if not isinstance(output, dict):
        return
    ids = [str(block.get("tool_use_id")) for block in _content(event)
           if block.get("type") == "tool_result"]
    name = report.tools.get(ids[0], "") if ids else ""
    if name == "WebSearch" or (not name and "query" in output and "results" in output):
        pages = []
        for item in output.get("results") or []:
            for page in (item.get("content") or []) if isinstance(item, dict) else []:
                if isinstance(page, dict) and isinstance(page.get("url"), str) and page["url"]:
                    pages.append((page["url"], str(page.get("title") or "")))
        count = output.get("searchCount")
        report.searches.append(SearchCall(pages, count if isinstance(count, int) else None))
    elif name == "WebFetch" or (not name and "url" in output and "code" in output):
        code, url = output.get("code"), output.get("url")
        if isinstance(code, int) and 200 <= code < 400 and isinstance(url, str) and url:
            report.fetched.append(url)


def _blank_status() -> dict:
    return {"checked": False, "checked_at": None, "installed": False, "version": None,
            "signed_in": False, "ready": False, "email": None, "organization": None,
            "plan": None, "problem": None, "usage": None, "extra_usage": None, "paused": None,
            "usage_page": USAGE_PAGE, "install_page": INSTALL_PAGE, "help_page": HELP_PAGE,
            "sign_in_command": SIGN_IN_COMMAND}


def _content(event: dict) -> list[dict]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [block for block in content if isinstance(block, dict)] if isinstance(
        content, list) else []


def _event(raw: bytes | str) -> dict | None:
    try:
        event = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None  # not an event (Claude Code prints nothing else on standard output)
    return event if isinstance(event, dict) else None


def _meters(limits) -> tuple[list[dict] | None, bool | None]:
    """The plan's meters as Settings shows them, and whether extra usage is on."""
    if not isinstance(limits, dict):
        return None, None
    extra = limits.get("extra_usage")
    enabled = extra.get("is_enabled") if isinstance(extra, dict) else None
    rows = []
    for row in limits.get("limits") or []:
        if not isinstance(row, dict) or not isinstance(row.get("percent"), (int, float)):
            continue
        kind = str(row.get("kind") or "")
        scope = row.get("scope") if isinstance(row.get("scope"), dict) else {}
        named = next((part.get("display_name") for part in (scope.get("model"),
                      scope.get("surface")) if isinstance(part, dict)
                      and part.get("display_name")), None)
        label = {"session": "this session", "weekly_all": "this week"}.get(
            kind, f"this week, {named}" if named else kind.replace("_", " "))
        rows.append({"label": label, "percent": round(row["percent"]),
                     "resets_at": _text(row.get("resets_at"))})
    return rows or None, enabled if isinstance(enabled, bool) else None


def _text(value) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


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
