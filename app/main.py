from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import register_exception_handlers
from app.api.routes.payments import router as payments_router
from app.config import get_settings
from app.db.session import create_engine, create_session_factory


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    engine = create_engine(get_settings().database_url)
    application.state.db_engine = engine
    application.state.session_factory = create_session_factory(engine)

    try:
        yield
    finally:
        await engine.dispose()
        application.state.db_engine = None
        application.state.session_factory = None


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level.upper())

    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=_lifespan,
    )
    application.state.db_engine = None
    application.state.session_factory = None
    register_exception_handlers(application)
    application.include_router(payments_router)

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
