"""Jobcu's local web server: serves the Jobcu screen and its internal API.

It only ever listens on this computer (127.0.0.1). Extra checks stop other
websites open in the same browser from using Jobcu behind the user's back.
"""

import logging
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from jobcu import COPYRIGHT, __version__, helpcopy, search
from jobcu.build import build_id
from jobcu.chatgpt_api import router as chatgpt_router
from jobcu.claude_api import router as claude_router
from jobcu.documents_api import router as documents_router
from jobcu.gemini_plan_api import router as gemini_plan_router
from jobcu.paths import data_dir, ensure_data_dir
from jobcu.quality_api import router as quality_router
from jobcu.reset import Mutations, ResetBusy
from jobcu.reset import router as reset_router
from jobcu.search_api import router as search_router
from jobcu.settings_api import router as settings_router

WEB_DIR = Path(__file__).resolve().parent / "web"

# Requests must be addressed to this computer by name. This blocks
# "DNS rebinding", where a website pretends to be 127.0.0.1.
LOCAL_HOSTS = ["127.0.0.1", "localhost"]

# Anything that changes data must come from Jobcu's own page. Other websites
# can't add this header without the browser asking Jobcu first (and Jobcu
# never agrees), and the Origin check catches the rest.
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
REQUEST_HEADER = "X-Jobcu"

SECURITY_HEADERS = {
    # Only load files from Jobcu itself: no outside scripts, fonts or trackers.
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # A search that an AI provider's spending cap stopped goes on waiting after a restart.
    search.manager.continue_waiting_search()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="Jobcu",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    mutations = Mutations()

    @app.middleware("http")
    async def protect_local_app(request: Request, call_next):
        if request.method in UNSAFE_METHODS:
            origin = request.headers.get("origin")
            host = request.headers.get("host", "")
            if request.headers.get(REQUEST_HEADER) != "1" or (
                origin is not None and origin != f"http://{host}"
            ):
                return JSONResponse(
                    {"error": "This request didn't come from the Jobcu page."},
                    status_code=403,
                )
        try:
            if request.method in UNSAFE_METHODS:
                with mutations.enter(reset=request.url.path == "/api/data/reset"):
                    response = await call_next(request)
            else:
                response = await call_next(request)
        except ResetBusy:
            response = JSONResponse(
                {"detail": "Wait for the current action to finish, then try again."},
                status_code=409,
            )
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    # Added last so it runs first.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)

    # The launcher sets this, so a newer copy of Jobcu can ask this one to stop.
    app.state.request_shutdown = None

    @app.get("/api/health")
    def health() -> dict:
        return {"app": "jobcu", "version": __version__, "build": build_id()}

    @app.post("/api/shutdown")
    def shutdown() -> JSONResponse:
        if app.state.request_shutdown is None:
            return JSONResponse({"stopping": False}, status_code=409)
        app.state.request_shutdown()
        return JSONResponse({"stopping": True})

    @app.get("/api/about")
    def about() -> dict:
        return {
            "version": __version__,
            "copyright": COPYRIGHT,
            "data_folder": str(data_dir()),
        }

    class HelpCopyRequest(BaseModel):
        note: str = Field(default="", max_length=10_000)

    class BrowserProblem(BaseModel):
        message: str = Field(default="", max_length=1000)
        where: str = Field(default="", max_length=300)

    @app.post("/api/browser-problem")
    def browser_problem(problem: BrowserProblem) -> dict:
        # An error in the page itself is otherwise seen by no one: in the log, a copy for help
        # carries it to whoever helps the person.
        logging.getLogger("jobcu.web").warning("Browser problem: %s (%s)", problem.message,
                                               problem.where)
        return {"logged": True}

    @app.post("/api/help-copy")
    def help_copy(request: HelpCopyRequest | None = None) -> FileResponse:
        # Made in the system's temporary folder and removed once the browser has it.
        handle, name = tempfile.mkstemp(prefix="jobcu-help-", suffix=".zip")
        os.close(handle)
        path = Path(name)
        try:
            helpcopy.write_copy(ensure_data_dir(), path, note=request.note if request else "")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return FileResponse(path, media_type="application/zip", filename=helpcopy.file_name(),
                            background=BackgroundTask(path.unlink, missing_ok=True))

    app.include_router(settings_router)
    app.include_router(chatgpt_router)
    app.include_router(claude_router)
    app.include_router(gemini_plan_router)
    app.include_router(documents_router)
    app.include_router(search_router)
    app.include_router(quality_router)
    app.include_router(reset_router)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
