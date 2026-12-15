"""The Gemini plan in Settings: whether the person's own Antigravity CLI (`agy`) is installed,
signed in with their personal Google account and ready (ai/antigravity_cli.py). Jobcu keeps no
Google sign-in of its own, so signing in and out happen in `agy` itself."""

from fastapi import APIRouter

from jobcu.ai.antigravity_cli import AntigravityCLI

router = APIRouter()


@router.get("/api/gemini-plan")
def gemini_plan_status() -> dict:
    """The last check, or a new one when it is older than a few minutes. No AI request."""
    return AntigravityCLI().status()


@router.post("/api/gemini-plan/check")
def check_gemini_plan() -> dict:
    """Check again now, after the person installed Antigravity CLI or signed in."""
    return AntigravityCLI().status(refresh=True)
