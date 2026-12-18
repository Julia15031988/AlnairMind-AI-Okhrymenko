"""FastAPI application factory and entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from fastapi import APIRouter, FastAPI
from starlette.middleware.body_limit import RequestBodyLimitMiddleware

from app.config import Settings
from app.db.session import check_schema_is_current, create_session_factory
from app.db.vector import EMBEDDING_DIMENSION
from app.embedding.base import EmbeddingConfig
from app.embedding.sentence_transformer import SentenceTransformerEmbedder
from app.errors import register_error_handlers
from app.routers.documents import router as documents_router
from app.routers.search import router as search_router
from app.services.processing import register_stored_documents
from app.storage import LocalDocumentStorage

# Shared by all document parsers. Parsing is CPU-bound and largely holds the GIL,
# so more threads would add memory use rather than throughput.
PARSER_CONCURRENCY = 2

# Storage work is blocking file I/O, not CPU-bound; it has its own bound so that
# slow disks cannot occupy the parser slots, and the other way round.
STORAGE_CONCURRENCY = 4
# One model call at a time: the model is shared and a GPU has limited memory.
EMBEDDING_CONCURRENCY = 1

system_router = APIRouter()


@system_router.get("/")
async def root() -> dict[str, str]:
    """Return basic application information."""
    return {
        "name": "AlnairMind AI",
        "status": "running",
    }


@system_router.get("/health")
async def health_check() -> dict[str, str]:
    """Report that the application process is able to serve requests."""
    return {"status": "ok"}


def create_app(settings: Settings) -> FastAPI:
    """Build an application instance configured by ``settings``.

    Creating the application touches no files. Storage is prepared, and
    abandoned staging directories are recovered, when the server starts.
    """

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        storage = application.state.storage
        # An unusable storage raises here, so the server refuses to start.
        await anyio.to_thread.run_sync(storage.initialize)
        await anyio.to_thread.run_sync(
            storage.recover_abandoned_staging, settings.staging_max_age_seconds
        )
        factory = application.state.session_factory
        if factory is not None:
            # A configured database must work, or the server refuses to start
            # (unreachable, or migrations not applied).
            engine = factory.kw["bind"]
            await anyio.to_thread.run_sync(check_schema_is_current, engine)
            await anyio.to_thread.run_sync(register_stored_documents, storage, factory)
        try:
            yield
        finally:
            if factory is not None:
                factory.kw["bind"].dispose()

    application = FastAPI(
        lifespan=lifespan,
        title="AlnairMind AI",
        description="AI-Powered Document Intelligence Platform",
        version="0.1.0",
    )
    application.state.settings = settings
    application.state.parser_limiter = anyio.CapacityLimiter(PARSER_CONCURRENCY)
    application.state.storage_limiter = anyio.CapacityLimiter(STORAGE_CONCURRENCY)
    application.state.embedding_limiter = anyio.CapacityLimiter(EMBEDDING_CONCURRENCY)
    # Loads nothing until the first embedding is requested.
    application.state.embedder = SentenceTransformerEmbedder(
        EmbeddingConfig(
            model_name=settings.embedding_model,
            revision=settings.embedding_model_revision,
            dimension=EMBEDDING_DIMENSION,
        ),
        device=settings.embedding_device,
        batch_size=settings.embedding_batch_size,
    )
    application.state.storage = LocalDocumentStorage(settings.storage_root)
    application.state.session_factory = (
        create_session_factory(settings.database_url.get_secret_value())
        if settings.database_url
        else None
    )

    # Applies to every HTTP route. See "Upload size limits" in README.md.
    application.add_middleware(
        RequestBodyLimitMiddleware,
        max_body_size=settings.max_request_body_bytes,
    )

    register_error_handlers(application)
    application.include_router(system_router)
    application.include_router(documents_router)
    application.include_router(search_router)
    return application


# Invalid configuration raises here, so the server fails to start.
app = create_app(Settings())
