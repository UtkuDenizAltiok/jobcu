"""The Claude plan in Settings: whether the person's own Claude Code is installed, signed in
with their plan and ready (ai/claude_code.py). Jobcu keeps no Claude sign-in of its own, so
there is nothing to sign in to or out of here: Claude Code's own `claude auth login` does that."""

from fastapi import APIRouter

from jobcu.ai.claude_code import ClaudeCode

router = APIRouter()


@router.get("/api/claude")
def claude_status() -> dict:
    """The last check, or a new one when it is older than a few minutes. No AI request."""
    return ClaudeCode().status()


@router.post("/api/claude/check")
def check_claude() -> dict:
    """Check again now, after the person installed Claude Code or signed in."""
    return ClaudeCode().status(refresh=True)
