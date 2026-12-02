"""Signing in with ChatGPT from Settings (ai/chatgpt_account.py), and the address on this
computer where OpenAI sends the person's browser back after they approve Jobcu."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from jobcu import search
from jobcu.ai.chatgpt_account import CALLBACK_PATH, ChatGPTAccount

router = APIRouter()


class SignInChoice(BaseModel):
    account: str | None = None  # a saved registration's client ID, to sign in to it again
    another: bool = False  # register Jobcu for another ChatGPT account
    allow_plan: bool = False  # ask again for permission to use the plan, after a "no"


@router.get("/api/chatgpt")
def chatgpt_status() -> dict:
    return ChatGPTAccount().status()


@router.post("/api/chatgpt/sign-in")
def start_sign_in(choice: SignInChoice, request: Request) -> dict:
    """OpenAI's sign-in address; the page opens it, and OpenAI returns to this Jobcu."""
    server = request.scope.get("server") or (None, request.url.port)
    port = server[1] or request.url.port
    if not port:
        raise HTTPException(status_code=400, detail="Jobcu couldn't tell its own address.")
    url = ChatGPTAccount().start_sign_in(port, client_id=choice.account, another=choice.another,
                                         allow_plan=choice.allow_plan)
    return {"url": url}


@router.post("/api/chatgpt/sign-out")
def sign_out() -> dict:
    current = search.manager.current
    if current is not None and current.status == "running":
        raise HTTPException(status_code=409,
                            detail="Stop the running search first, then sign out.")
    account = ChatGPTAccount()
    message = account.sign_out()
    return {**account.status(), "message": message}


@router.post("/api/chatgpt/welcome-seen")
def welcome_seen() -> dict:
    account = ChatGPTAccount()
    account.welcome_seen()
    return account.status()


@router.get(CALLBACK_PATH, include_in_schema=False)
def sign_in_returned(request: Request) -> RedirectResponse:
    """OpenAI's answer arrives here once; the settings page then shows how it went."""
    ChatGPTAccount().finish_sign_in(dict(request.query_params))
    return RedirectResponse("/?chatgpt=1#/settings", status_code=303)
