"""The webhook body limit applies while the body streams, not after it is buffered."""

import asyncio

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from src.middleware.body_limit import BodySizeLimitMiddleware


def _app(limit: int) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        BodySizeLimitMiddleware, paths=frozenset({"/limited"}), max_bytes=lambda: limit
    )

    @app.post("/limited")
    async def limited(request: Request) -> dict:
        return {"size": len(await request.body())}

    @app.post("/open")
    async def open_path(request: Request) -> dict:
        return {"size": len(await request.body())}

    return app


def test_declared_oversize_is_rejected():
    with TestClient(_app(10)) as client:
        response = client.post("/limited", content=b"x" * 11)
    assert response.status_code == 413


def test_body_at_the_limit_is_accepted():
    with TestClient(_app(10)) as client:
        response = client.post("/limited", content=b"x" * 10)
    assert response.status_code == 200
    assert response.json() == {"size": 10}


def test_chunked_body_without_content_length_is_rejected():
    def chunks():
        yield b"x" * 8
        yield b"x" * 8

    with TestClient(_app(10)) as client:
        response = client.post("/limited", content=chunks())
    assert response.status_code == 413


def test_other_paths_are_not_limited():
    with TestClient(_app(10)) as client:
        response = client.post("/open", content=b"x" * 100)
    assert response.status_code == 200


def test_streaming_stops_reading_once_over_the_limit():
    """No Content-Length and many chunks: reading stops at the first chunk past the limit."""
    app = _app(10)
    chunks_served = 0
    sent: list[dict] = []

    async def receive():
        nonlocal chunks_served
        chunks_served += 1
        return {"type": "http.request", "body": b"x" * 6, "more_body": True}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/limited",
        "raw_path": b"/limited",
        "query_string": b"",
        "headers": [],
        "scheme": "http",
        "server": ("test", 80),
        "client": ("test", 1),
        "http_version": "1.1",
        "root_path": "",
        "app": app,
    }
    asyncio.run(app(scope, receive, send))

    assert chunks_served == 2  # 6 bytes fit, the second chunk crosses the limit
    assert sent[0]["status"] == 413
