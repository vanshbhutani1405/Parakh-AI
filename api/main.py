"""FastAPI application.

Deploy:     uvicorn api.main:app --host 0.0.0.0 --port $PORT
Local:      python -m api.main        (also correct on Windows, see below)

Importing `core.db` selects Windows' selector event loop policy, which psycopg's async mode needs.
Uvicorn's own CLI on Windows builds its loop from an explicit factory that ignores that policy, so
on Windows run `python -m api.main`, or pass `--loop asyncio.SelectorEventLoop` to the CLI.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import core.db  # noqa: F401  (applies the Windows event loop policy before any loop exists)
from api.analyst import Analyst
from api.dispatch import LiveKitGateway
from api.evaluator import Evaluator, groq_generate
from api.routes import router
from core.db import make_engine
from core.planner import live_generate
from core.settings import Settings

logger = logging.getLogger("parakh.api")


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
        if start_evaluator and (evaluate_generate or settings.groq_api_key):
            evaluator = Evaluator(
                app.state.db,
                evaluate_generate or groq_generate(settings.groq_api_key, settings.eval_model),
                settings.eval_model,
            )
            tasks.append(asyncio.create_task(evaluator.run(stop), name="evaluator"))
        elif start_evaluator:
            logger.warning("evaluator_disabled reason=no_groq_api_key; evaluate jobs stay queued")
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
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(router)
    return app


app = create_app()


def main() -> None:
    config = uvicorn.Config(app, host="127.0.0.1", port=8000)
    asyncio.run(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
