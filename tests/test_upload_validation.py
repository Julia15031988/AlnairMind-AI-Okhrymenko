"""Integration tests for common validation and the error response contract."""

import pytest
from fastapi.testclient import TestClient

from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import make_docx, make_pdf
from tests.helpers import (
    MULTIPART_CONTENT_TYPE,
    UPLOAD_URL,
    assert_accepted,
    raw_body,
    raw_part,
)

HEADERS = {"Content-Type": MULTIPART_CONTENT_TYPE}


def post(client: TestClient, *parts: bytes) -> tuple[int, dict[str, object]]:
    response = client.post(UPLOAD_URL, content=raw_body(*parts), headers=HEADERS)
    return response.status_code, response.json()


def assert_error(result: tuple[int, dict[str, object]], status: int, code: str) -> None:
    assert result[0] == status
    assert set(result[1]) == {"detail", "code"}
    assert result[1]["code"] == code
    assert result[1]["detail"]


@pytest.mark.parametrize(
    ("filename", "content_type", "content"),
    [
        ("Звіт.pdf", PDF_MIME_TYPE, make_pdf()),
        ("ДОГОВІР.DOCX", DOCX_MIME_TYPE, make_docx()),
    ],
    ids=["pdf", "docx"],
)
def test_unicode_and_uppercase_names_are_accepted(
    client: TestClient, filename: str, content_type: str, content: bytes
) -> None:
    response = client.post(
        UPLOAD_URL, files={"file": (filename, content, content_type)}
    )

    assert response.status_code == 200
    assert_accepted(response.json(), filename, content_type, content)


@pytest.mark.parametrize(
    "disposition",
    [
        b'name="file"; filename=""',
        b'name="file"; filename="   "',
        b'name="file"; filename="../../a.pdf"',
        b'name="file"; filename="..\\..\\a.pdf"',
        b'name="file"; filename="C:\\dir\\a.pdf"',
        b'name="file"; filename="C:\\\\dir\\\\a.pdf"',
        b'name="file"; filename=C:\\dir\\a.pdf',
        b'name="file"; filename="\\\\\\\\host\\\\share\\\\a.pdf"',
        b'name="file"; filename="a\x00.pdf"',
        b'name="file"; filename="a\x01.pdf"',
        b'name="file"; filename="a\x7f.pdf"',
        b'name="file"; filename=".pdf"',
    ],
)
def test_invalid_filename_returns_422(client: TestClient, disposition: bytes) -> None:
    result = post(client, raw_part(disposition))

    assert_error(result, 422, "invalid_filename")


def test_escaped_quote_in_a_filename_is_accepted(client: TestClient) -> None:
    status, body = post(client, raw_part(b'name="file"; filename="a\\"b.pdf"'))

    assert status == 200
    assert body["filename"] == 'a"b.pdf'


@pytest.mark.parametrize(
    ("disposition", "content_type", "data", "status", "code"),
    [
        ('filename="a.txt"', PDF_MIME_TYPE, b"x", 415, "unsupported_media_type"),
        ('filename="a.pdf"', None, b"x", 415, "unsupported_media_type"),
        ('filename="a.pdf"', DOCX_MIME_TYPE, b"x", 415, "type_mismatch"),
        ('filename="a.docx"', PDF_MIME_TYPE, b"x", 415, "type_mismatch"),
        ('filename="a.pdf"', PDF_MIME_TYPE, b"", 422, "empty_file"),
    ],
)
def test_rejected_document(
    client: TestClient,
    disposition: str,
    content_type: str | None,
    data: bytes,
    status: int,
    code: str,
) -> None:
    part = raw_part(f'name="file"; {disposition}', content_type, data)

    assert_error(post(client, part), status, code)


EXTRA_PARTS = {
    "duplicate-file": raw_part(),
    "duplicate-text": raw_part('name="file"', None),
    "other-file": raw_part('name="other"; filename="b.pdf"'),
    "text-field": raw_part('name="comment"', None),
}


@pytest.mark.parametrize("extra", EXTRA_PARTS)
def test_extra_part_before_the_file_returns_422(client: TestClient, extra: str) -> None:
    result = post(client, EXTRA_PARTS[extra], raw_part())

    assert_error(result, 422, "unexpected_parts")


@pytest.mark.parametrize("extra", ["duplicate-file", "other-file", "text-field"])
def test_extra_part_after_the_file_returns_422(client: TestClient, extra: str) -> None:
    result = post(client, raw_part(), EXTRA_PARTS[extra])

    assert_error(result, 422, "unexpected_parts")


@pytest.mark.parametrize(
    "parts",
    [
        [raw_part('name="other"; filename="a.pdf"')],
        [raw_part('name="file"', None)],
        [raw_part(), raw_part('name="file"', None)],
    ],
    ids=["missing-file", "file-is-text", "text-duplicate-last"],
)
def test_fastapi_validation_response_is_preserved(
    client: TestClient, parts: list[bytes]
) -> None:
    status, body = post(client, *parts)

    assert status == 422
    assert set(body) == {"detail"}
    assert isinstance(body["detail"], list)


def test_error_does_not_echo_submitted_values(client: TestClient) -> None:
    part = raw_part('name="file"; filename="/secret/path.pdf"', data=b"private")

    _, body = post(client, part)

    assert "secret" not in str(body) and "private" not in str(body)


def test_duplicates_cannot_exceed_the_request_body_limit(
    small_client: TestClient, parsed_requests: list[None]
) -> None:
    part = raw_part(data=b"x" * 900)
    response = small_client.post(
        UPLOAD_URL, content=raw_body(part, part), headers=HEADERS
    )

    assert response.status_code == 413
    assert not parsed_requests


def test_openapi_references_resolve_and_describe_errors(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    components = schema["components"]["schemas"]
    responses = schema["paths"][UPLOAD_URL]["post"]["responses"]

    def references(node: object) -> list[str]:
        if isinstance(node, dict):
            own = [node["$ref"]] if "$ref" in node else []
            return own + [r for value in node.values() for r in references(value)]
        if isinstance(node, list):
            return [r for value in node for r in references(value)]
        return []

    assert {"413", "415", "422"} <= set(responses)
    assert all(ref.rsplit("/", 1)[1] in components for ref in references(schema))
    assert set(components["ErrorResponse"]["required"]) == {"detail", "code"}
