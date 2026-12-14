"""Request limits over real TCP connections to Uvicorn on the loopback interface."""

import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn
from fastapi import FastAPI

from tests.conftest import SMALL_DOCUMENT_LIMIT, SMALL_OVERHEAD
from tests.factories import pdf_of_size
from tests.helpers import (
    MULTIPART_CONTENT_TYPE,
    PART_HEAD,
    UPLOAD_URL,
    multipart_body,
    multipart_file,
)

BODY_LIMIT = SMALL_DOCUMENT_LIMIT + SMALL_OVERHEAD


@pytest.fixture(params=["h11", "httptools"])
def port(small_app: FastAPI, request: pytest.FixtureRequest) -> Iterator[int]:
    config = uvicorn.Config(
        small_app,
        host="127.0.0.1",
        port=0,
        http=request.param,
        lifespan="off",
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "server not started"
        time.sleep(0.01)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def exchange(port: int, headers: str, *chunks: bytes) -> int:
    """Send a raw upload request and return the status of the first response."""
    head = (
        f"POST {UPLOAD_URL} HTTP/1.1\r\nHost: localhost\r\n"
        f"Content-Type: {MULTIPART_CONTENT_TYPE}\r\n{headers}\r\n\r\n"
    )
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        connection.sendall(head.encode())
        for chunk in chunks:
            connection.sendall(chunk)
        with connection.makefile("rb") as response:
            return int(response.readline().split()[1])


def chunked(data: bytes) -> bytes:
    return f"{len(data):x}\r\n".encode() + data + b"\r\n"


def test_upload_within_limit_is_accepted(port: int) -> None:
    body = multipart_file(pdf_of_size(SMALL_DOCUMENT_LIMIT))

    assert exchange(port, f"Content-Length: {len(body)}", body) == 200


def test_declared_oversized_request_is_answered_before_the_body_is_sent(
    port: int, parsed_requests: list[None]
) -> None:
    assert exchange(port, f"Content-Length: {BODY_LIMIT + 1}") == 413
    assert not parsed_requests


def test_oversized_chunked_request_is_answered_before_it_ends(
    port: int, parsed_requests: list[None]
) -> None:
    # The terminating zero-length chunk is never sent.
    status = exchange(
        port,
        "Transfer-Encoding: chunked",
        chunked(PART_HEAD),
        chunked(b"x" * BODY_LIMIT),
    )

    assert status == 413
    assert not parsed_requests


def test_understated_content_length_truncates_the_body(port: int) -> None:
    """The HTTP server frames the request by Content-Length.

    Bytes beyond it never reach the application as part of this request, so the
    outcome is a rejected incomplete upload, not a bypass of the limit. The
    server may answer 400 instead, after reading the surplus bytes as a
    malformed follow-up request.
    """
    body = multipart_body(SMALL_DOCUMENT_LIMIT)

    status = exchange(port, f"Content-Length: {len(PART_HEAD) + 10}", body)

    assert status in {400, 422}
