"""Facts about the machine, code and services behind a run (no secrets)."""

import os
import platform
import subprocess
import sys
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

PACKAGES = (
    "fastapi",
    "starlette",
    "pydantic",
    "sqlalchemy",
    "psycopg",
    "alembic",
    "pypdf",
    "defusedxml",
    "sentence-transformers",
    "transformers",
    "torch",
    "numpy",
)
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def package_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for name in PACKAGES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def database_facts(url: str) -> dict[str, str | None]:
    """Server and pgvector versions. The URL itself is never recorded."""
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            server = connection.scalar(text("SHOW server_version"))
            vector = connection.scalar(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
    finally:
        engine.dispose()
    return {"postgresql": server, "pgvector": vector}


def collect(
    *, database_url: str | None = None, device: str | None = None
) -> dict[str, Any]:
    """Everything needed to judge whether two runs are comparable."""
    status = _git("status", "--porcelain")
    return {
        "created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": _git("rev-parse", "HEAD"),
        "git_branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "git_dirty": None if status is None else bool(status),
        "python": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "packages": package_versions(),
        "database": database_facts(database_url) if database_url else None,
        "embedding_device": device,
    }
