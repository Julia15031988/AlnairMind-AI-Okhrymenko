"""Helpers for building multipart requests and driving the app over ASGI."""

import asyncio
import hashlib
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from starlette.types import ASGIApp, Message

from tests.factories import make_pdf

BOUNDARY = "test-boundary"
MULTIPART_CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"
PDF_MIME_TYPE = "application/pdf"
UPLOAD_URL = "/documents/upload"

PART_HEAD = (
    f"--{BOUNDARY}\r\n"
    'Content-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
    f"Content-Type: {PDF_MIME_TYPE}\r\n\r\n"
).encode()
PART_TAIL = f"\r\n--{BOUNDARY}--\r\n".encode()


def assert_accepted(
    body: dict[str, Any], filename: str, content_type: str, content: bytes
) -> None:
    """Check the whole success response for one uploaded file."""
    assert set(body) == {
        "document_id",
        "filename",
        "content_type",
        "size_bytes",
        "sha256",
        "created_at",
    }
    assert body["filename"] == filename
    assert body["content_type"] == content_type
    assert body["size_bytes"] == len(content)
    assert body["sha256"] == hashlib.sha256(content).hexdigest()
    assert UUID(body["document_id"]).version == 4
    assert datetime.fromisoformat(body["created_at"]).utcoffset() == timedelta(0)


def raw_part(
    disposition: str | bytes = 'name="file"; filename="a.pdf"',
    content_type: str | None = PDF_MIME_TYPE,
    data: bytes = make_pdf(),
) -> bytes:
    """Return one part with full control over its headers.

    HTTP clients escape some characters in filenames, which would hide the case
    under test.
    """
    if isinstance(disposition, str):
        disposition = disposition.encode()
    head = f"--{BOUNDARY}\r\n".encode()
    head += b"Content-Disposition: form-data; " + disposition + b"\r\n"
    if content_type is not None:
        head += f"Content-Type: {content_type}\r\n".encode()
    return head + b"\r\n" + data + b"\r\n"


def raw_body(*parts: bytes) -> bytes:
    """Close a sequence of parts into a complete multipart body."""
    return b"".join(parts) + f"--{BOUNDARY}--\r\n".encode()


def multipart_file(data: bytes) -> bytes:
    """Return a complete multipart body whose one file contains ``data``."""
    return PART_HEAD + data + PART_TAIL


def multipart_body(size: int) -> bytes:
    """Return a multipart body with a file of ``size`` bytes that is not a PDF."""
    return multipart_file(b"x" * size)


def body_message(chunk: bytes, *, more: bool) -> Message:
    return {"type": "http.request", "body": chunk, "more_body": more}


@dataclass
class AsgiResult:
    status: int | None
    body: bytes
    messages_read: int


def call_upload(
    app: ASGIApp,
    messages: Iterable[Message],
    *,
    content_length: int | None = None,
    cancel_when_idle: bool = False,
    cancel_when: threading.Event | None = None,
) -> AsgiResult:
    """Send raw ASGI messages to the upload endpoint.

    Unlike an HTTP client, this lets ``Content-Length`` disagree with the body.
    With ``cancel_when_idle`` the request task is cancelled once all messages
    have been consumed, as happens when a server aborts a stalled request.
    ``cancel_when`` instead cancels as soon as that event is set.
    """
    queue = list(messages)
    headers = [(b"content-type", MULTIPART_CONTENT_TYPE.encode())]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))
    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": UPLOAD_URL,
        "raw_path": UPLOAD_URL.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": headers,
    }
    result = AsgiResult(status=None, body=b"", messages_read=0)

    async def run() -> None:
        idle = asyncio.Event()

        async def receive() -> Message:
            if not queue:
                idle.set()
                await asyncio.Event().wait()
            result.messages_read += 1
            return queue.pop(0)

        async def send(message: Message) -> None:
            if message["type"] == "http.response.start":
                result.status = message["status"]
            elif message["type"] == "http.response.body":
                result.body += message.get("body", b"")

        request = asyncio.ensure_future(app(scope, receive, send))
        if cancel_when is not None:
            assert await asyncio.to_thread(cancel_when.wait, 5)
            request.cancel()
            await asyncio.wait({request}, timeout=5)
        elif cancel_when_idle:
            await asyncio.wait_for(idle.wait(), timeout=5)
            request.cancel()
            await asyncio.wait({request})
        else:
            await asyncio.wait_for(request, timeout=5)

    asyncio.run(run())
    return result
