"""Document models."""

from datetime import datetime, timedelta

from pydantic import UUID4, AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class DocumentMetadata(BaseModel):
    """Description of one successfully validated and stored upload.

    The same model is persisted as ``metadata.json`` next to the document.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID4 = Field(
        description="Random identifier, new for every successful upload."
    )
    filename: str = Field(
        description="As sent by the client. Untrusted: never build a path from it."
    )
    content_type: str = Field(description="The accepted MIME type.")
    size_bytes: int = Field(gt=0, description="Size of the uploaded file.")
    sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="SHA-256 of the uploaded bytes, in lowercase hexadecimal.",
    )
    created_at: AwareDatetime = Field(
        description="UTC time at which the upload was accepted."
    )

    @field_validator("created_at")
    @classmethod
    def _require_utc(cls, value: datetime) -> datetime:
        if value.utcoffset() != timedelta(0):
            raise ValueError("created_at must be in UTC")
        return value
