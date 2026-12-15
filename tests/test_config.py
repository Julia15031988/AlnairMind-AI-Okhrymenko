"""Tests for settings and the application factory."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SIZE_VARIABLE = "ALNAIR_MAX_DOCUMENT_SIZE_BYTES"
OVERHEAD_VARIABLE = "ALNAIR_MULTIPART_OVERHEAD_BYTES"
PAGES_VARIABLE = "ALNAIR_MAX_PDF_PAGES"


def test_default_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALNAIR_STORAGE_ROOT")
    settings = Settings()

    assert settings.max_document_size_bytes == 20_971_520
    assert settings.multipart_overhead_bytes == 65_536
    assert settings.max_request_body_bytes == 21_037_056
    assert settings.max_pdf_pages == 1000
    assert settings.max_docx_entries == 1000
    assert settings.max_docx_uncompressed_bytes == 104_857_600
    assert settings.max_docx_compression_ratio == 100
    assert settings.max_docx_xml_part_bytes == 20_971_520
    assert settings.storage_root == Path("data/documents")
    assert settings.staging_max_age_seconds == 86_400
    assert settings.max_extracted_characters == 1_000_000


def test_environment_variables_override_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SIZE_VARIABLE, "100")
    monkeypatch.setenv(OVERHEAD_VARIABLE, "7")
    monkeypatch.setenv(PAGES_VARIABLE, "3")

    settings = Settings()

    assert settings.max_document_size_bytes == 100
    assert settings.max_request_body_bytes == 107
    assert settings.max_pdf_pages == 3


@pytest.mark.parametrize("variable", [SIZE_VARIABLE, OVERHEAD_VARIABLE, PAGES_VARIABLE])
@pytest.mark.parametrize("value", ["0", "-1", "1.5", "20MB", ""])
def test_invalid_environment_value_is_rejected(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize(
    "field",
    [
        "max_document_size_bytes",
        "multipart_overhead_bytes",
        "max_pdf_pages",
        "max_docx_entries",
        "max_docx_uncompressed_bytes",
        "max_docx_compression_ratio",
        "max_docx_xml_part_bytes",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_limit_is_rejected(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({field: value})


def test_settings_are_immutable() -> None:
    settings = Settings()

    with pytest.raises(ValidationError):
        settings.max_document_size_bytes = 1


def test_each_application_keeps_its_own_settings() -> None:
    first = create_app(Settings(max_document_size_bytes=1))
    second = create_app(Settings(max_document_size_bytes=2))

    assert first is not second
    assert first.state.settings.max_document_size_bytes == 1
    assert second.state.settings.max_document_size_bytes == 2


def test_invalid_configuration_stops_application_startup() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=PROJECT_ROOT,
        env={**os.environ, SIZE_VARIABLE: "0"},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode != 0
    assert "max_document_size_bytes" in result.stderr


def test_env_example_lists_exactly_the_supported_variables() -> None:
    text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    lines = text.splitlines()
    example = dict(line.split("=", 1) for line in lines if line.startswith("ALNAIR_"))

    defaults = {
        f"ALNAIR_{name.upper()}": (
            field.default.as_posix()
            if isinstance(field.default, Path)
            else str(field.default)
        )
        for name, field in Settings.model_fields.items()
        if field.default is not None
    }
    assert example == defaults
    # Settings without a default are shown commented out: an empty value would be
    # invalid, and the feature stays off until the line is enabled.
    optional = [
        f"ALNAIR_{name.upper()}"
        for name, field in Settings.model_fields.items()
        if field.default is None
    ]
    assert optional == ["ALNAIR_DATABASE_URL"]
    assert all(f"# {name}=" in text for name in optional)


@pytest.mark.parametrize(
    "field",
    [
        "max_docx_entries",
        "max_docx_uncompressed_bytes",
        "max_docx_compression_ratio",
        "max_docx_xml_part_bytes",
    ],
)
def test_docx_limit_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    variable = f"ALNAIR_{field.upper()}"
    monkeypatch.setenv(variable, "7")
    assert getattr(Settings(), field) == 7

    monkeypatch.setenv(variable, "0")
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("value", ["", "."])
def test_storage_root_must_name_a_dedicated_directory(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(storage_root=Path(value))


def test_storage_root_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ALNAIR_STORAGE_ROOT", str(tmp_path / "docs"))
    monkeypatch.setenv("ALNAIR_STAGING_MAX_AGE_SECONDS", "5")

    settings = Settings()

    assert settings.storage_root == tmp_path / "docs"
    assert settings.staging_max_age_seconds == 5


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "x"])
def test_invalid_staging_age_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("ALNAIR_STAGING_MAX_AGE_SECONDS", value)
    with pytest.raises(ValidationError):
        Settings()


def test_creating_the_application_touches_no_files(tmp_path: Path) -> None:
    root = tmp_path / "never-created"
    create_app(Settings(storage_root=root))
    assert not root.exists()
