"""FastAPI application entry point."""

from fastapi import FastAPI

from app.routers.documents import router as documents_router

app = FastAPI(
    title="AlnairMind AI",
    description="AI-Powered Document Intelligence Platform",
    version="0.1.0",
)

app.include_router(documents_router)


@app.get("/")
async def root() -> dict[str, str]:
    """Return basic application information."""
    return {
        "name": "AlnairMind AI",
        "status": "running",
    }


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Report that the application process is able to serve requests."""
    return {"status": "ok"}
