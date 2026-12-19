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
from api.dispatch import LiveKitGateway
from api.routes import router
from core.db import make_engine
from core.planner import live_generate
from core.settings import Settings

logger = logging.getLogger("parakh.api")


def create_app(
    settings: Settings | None = None, db=None, gateway=None, generate=None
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
        try:
            yield
        finally:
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
