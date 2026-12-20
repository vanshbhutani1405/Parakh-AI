"""FastAPI application.

Deploy:     uvicorn api.main:app --host 0.0.0.0 --port $PORT      (Render; see render.yaml)
Local:      python -m api.main        (also correct on Windows, see below)
Health:     GET /healthz (process is up), GET /readyz (database reachable). Neither returns details.

Importing `core.db` selects Windows' selector event loop policy, which psycopg's async mode needs.
Uvicorn's own CLI on Windows builds its loop from an explicit factory that ignores that policy, so
on Windows run `python -m api.main`, or pass `--loop asyncio.SelectorEventLoop` to the CLI.
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

import core.db  # noqa: F401  (applies the Windows event loop policy before any loop exists)
from api.analyst import Analyst
from api.dispatch import LiveKitGateway
from api.evaluator import Evaluator, groq_generate
from api.routes import router
from core.db import make_engine
from core.planner import live_generate
from core.settings import Settings

# Uvicorn configures only its own loggers; without this the Analyst, Evaluator and API logs
# (INFO) would not show on Render. A no-op if logging is already configured.
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("parakh.api")

READY_TIMEOUT_S = 3.0


def create_app(
    settings: Settings | None = None,
    db=None,
    gateway=None,
    generate=None,
    analyst_generate=None,
    start_analyst: bool = True,
    evaluate_generate=None,
    start_evaluator: bool = True,
) -> FastAPI:
    """Dependencies left as None are built from the environment when the app starts."""
    if settings is None:
        load_dotenv()
        settings = Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.db = db or make_engine(settings.database_url)
        app.state.gateway = gateway or LiveKitGateway(settings)
        app.state.generate = generate or live_generate(settings.live_model)
        stop, tasks = asyncio.Event(), []
        app.state.consumers = []
        # Two separate consumers in this process. Neither is called by the voice agent, which never
        # waits for them: the Analyst writes only the ledger, the Evaluator only `evaluations`.
        if start_analyst:
            analyst = Analyst(
                app.state.db,
                analyst_generate or live_generate(settings.analyst_model or settings.live_model),
                rpm=settings.analyst_rpm,
                tpm=settings.analyst_tpm,
            )
            tasks.append(asyncio.create_task(analyst.run(stop), name="analyst"))
            app.state.consumers.append("analyst")
        if start_evaluator and (evaluate_generate or settings.groq_api_key):
            evaluator = Evaluator(
                app.state.db,
                evaluate_generate or groq_generate(settings.groq_api_key, settings.eval_model),
                settings.eval_model,
            )
            tasks.append(asyncio.create_task(evaluator.run(stop), name="evaluator"))
            app.state.consumers.append("evaluator")
        elif start_evaluator:
            logger.warning("evaluator_disabled reason=no_groq_api_key; evaluate jobs stay queued")
        logger.info("api_started consumers=%s", ",".join(app.state.consumers) or "none")
        try:
            yield
        finally:
            stop.set()
            for task in tasks:
                try:
                    await asyncio.wait_for(task, 5)
                except (TimeoutError, asyncio.CancelledError):
                    task.cancel()
            if db is None:
                await app.state.db.dispose()

    app = FastAPI(title="Parakh AI", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.web_origin.rstrip("/")],
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        """Liveness for the platform. Static: no database, no configuration, nothing sensitive."""
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz():
        """Readiness: can this process reach its database? Answers only ready or unavailable."""
        try:
            async with asyncio.timeout(READY_TIMEOUT_S):
                async with app.state.db.connect() as conn:
                    await conn.execute(text("SELECT 1"))
        except Exception as exc:
            logger.warning("not_ready error=%s", type(exc).__name__)
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ready"}

    return app


app = create_app()


def main() -> None:
    config = uvicorn.Config(app, host="127.0.0.1", port=8000)
    asyncio.run(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
