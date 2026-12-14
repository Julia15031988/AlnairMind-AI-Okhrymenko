"""FastAPI application factory and entry point."""

import anyio
from fastapi import APIRouter, FastAPI
from starlette.middleware.body_limit import RequestBodyLimitMiddleware

from app.config import Settings
from app.errors import register_error_handlers
from app.routers.documents import router as documents_router

# Shared by all document parsers. Parsing is CPU-bound and largely holds the GIL,
# so more threads would add memory use rather than throughput.
PARSER_CONCURRENCY = 2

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
    """Build an application instance configured by ``settings``."""
    application = FastAPI(
        title="AlnairMind AI",
        description="AI-Powered Document Intelligence Platform",
        version="0.1.0",
    )
    application.state.settings = settings
    application.state.parser_limiter = anyio.CapacityLimiter(PARSER_CONCURRENCY)

    # Applies to every HTTP route. See "Upload size limits" in README.md.
    application.add_middleware(
        RequestBodyLimitMiddleware,
        max_body_size=settings.max_request_body_bytes,
    )

    register_error_handlers(application)
    application.include_router(system_router)
    application.include_router(documents_router)
    return application


# Invalid configuration raises here, so the server fails to start.
app = create_app(Settings())
