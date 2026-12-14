"""Tests for document-size and request-body limits, and malformed requests."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import SMALL_DOCUMENT_LIMIT, SMALL_OVERHEAD
from tests.factories import make_pdf, pdf_of_size
from tests.helpers import (
    MULTIPART_CONTENT_TYPE,
    PART_HEAD,
    PART_TAIL,
    PDF_MIME_TYPE,
    UPLOAD_URL,
    body_message,
    call_upload,
    multipart_body,
)

BODY_LIMIT = SMALL_DOCUMENT_LIMIT + SMALL_OVERHEAD
DOCUMENT_TOO_LARGE = {
    "detail": "The document exceeds the maximum allowed size.",
    "code": "payload_too_large",
}
BODY_TOO_LARGE = {"detail": "Content Too Large"}
HEADERS = {"Content-Type": MULTIPART_CONTENT_TYPE}
OVERSIZED_FILE = BODY_LIMIT * 4


def upload(client: TestClient, size: int) -> tuple[int, dict[str, str]]:
    """Upload a structurally valid PDF of exactly ``size`` bytes."""
    response = client.post(
        UPLOAD_URL, files={"file": ("a.pdf", pdf_of_size(size), PDF_MIME_TYPE)}
    )
    return response.status_code, response.json()


@pytest.mark.parametrize(
    "size", [len(make_pdf()), SMALL_DOCUMENT_LIMIT - 1, SMALL_DOCUMENT_LIMIT]
)
def test_document_within_limit_is_accepted(small_client: TestClient, size: int) -> None:
    assert upload(small_client, size)[0] == 200


def test_document_one_byte_over_limit_is_rejected(
    small_client: TestClient, parsed_requests: list[None]
) -> None:
    result = upload(small_client, SMALL_DOCUMENT_LIMIT + 1)

    assert result == (413, DOCUMENT_TOO_LARGE)
    # The body fitted within the request limit, so it was parsed.
    assert parsed_requests


def test_declared_oversized_request_returns_plain_text_413(
    small_client: TestClient, parsed_requests: list[None]
) -> None:
    response = small_client.post(
        UPLOAD_URL, content=multipart_body(OVERSIZED_FILE), headers=HEADERS
    )

    assert response.status_code == 413
    assert response.text == "Content Too Large"
    assert not parsed_requests


def test_declared_oversized_request_is_rejected_without_reading_the_body(
    small_app: FastAPI, parsed_requests: list[None]
) -> None:
    result = call_upload(small_app, [], content_length=BODY_LIMIT + 1)

    assert result.status == 413
    assert result.messages_read == 0
    assert not parsed_requests


def test_streamed_request_without_content_length_returns_413(
    small_client: TestClient, parsed_requests: list[None]
) -> None:
    chunks = [PART_HEAD, *[b"x" * 500] * 10, PART_TAIL]

    response = small_client.post(UPLOAD_URL, content=iter(chunks), headers=HEADERS)

    assert "content-length" not in response.request.headers
    assert response.status_code == 413
    assert response.json() == BODY_TOO_LARGE
    assert not parsed_requests


@pytest.mark.parametrize("content_length", [None, 10], ids=["absent", "understated"])
def test_limit_counts_received_bytes(
    small_app: FastAPI, parsed_requests: list[None], content_length: int | None
) -> None:
    messages = [body_message(PART_HEAD, more=True)]
    messages += [body_message(b"x" * 500, more=True)] * 10
    messages += [body_message(PART_TAIL, more=False)]

    result = call_upload(small_app, messages, content_length=content_length)

    assert result.status == 413
    # Reading stopped as soon as the limit was crossed.
    assert result.messages_read < len(messages)
    assert not parsed_requests


@pytest.mark.parametrize(
    ("body_size", "is_parsed"), [(BODY_LIMIT, True), (BODY_LIMIT + 1, False)]
)
def test_request_body_limit_boundary(
    small_client: TestClient,
    parsed_requests: list[None],
    body_size: int,
    is_parsed: bool,
) -> None:
    body = multipart_body(body_size - len(PART_HEAD) - len(PART_TAIL))
    assert len(body) == body_size

    response = small_client.post(UPLOAD_URL, content=body, headers=HEADERS)

    # Within the body limit the file is still over its own limit, which is
    # checked before its (invalid) content is looked at.
    assert response.status_code == 413
    if is_parsed:
        assert response.json() == DOCUMENT_TOO_LARGE
    else:
        assert response.text == "Content Too Large"  # declared length, plain text
    assert bool(parsed_requests) is is_parsed


@pytest.mark.parametrize("path", ["/", "/health", "/does-not-exist"])
def test_declared_oversized_body_is_rejected_on_every_route(
    small_client: TestClient, path: str
) -> None:
    response = small_client.request("GET", path, content=b"x" * (BODY_LIMIT + 1))

    assert response.status_code == 413


def test_streamed_body_is_not_counted_on_routes_that_never_read_it(
    small_client: TestClient,
) -> None:
    response = small_client.request(
        "GET", "/health", content=iter([b"x" * (BODY_LIMIT + 1)])
    )

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("body", "content_type", "status"),
    [
        (b"not multipart at all", MULTIPART_CONTENT_TYPE, 400),
        (b"x", "multipart/form-data", 400),
        (b"", MULTIPART_CONTENT_TYPE, 422),
        (PART_HEAD[:40], MULTIPART_CONTENT_TYPE, 422),
        (PART_HEAD + b"x" * 100, MULTIPART_CONTENT_TYPE, 422),
    ],
    ids=["garbage", "no-boundary", "empty", "cut-headers", "truncated-file"],
)
def test_malformed_multipart_is_rejected(
    small_client: TestClient,
    body: bytes,
    content_type: str,
    status: int,
) -> None:
    response = small_client.post(
        UPLOAD_URL, content=body, headers={"Content-Type": content_type}
    )

    assert response.status_code == status
