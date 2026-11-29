"""Tests for the FastAPI server and webhook endpoint — Phase 1."""

import asyncio
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.webhooks import router
from src.config import settings
from src.review.store import InMemoryReviewStore


def reviewable_payload(number=42):
    return {
        "action": "opened",
        "pull_request": {
            "number": number,
            "title": "feat: add login endpoint",
            "base": {"sha": "a" * 40},
            "head": {"sha": "b" * 40},
        },
        "repository": {"full_name": "test-owner/test-repo"},
        "installation": {"id": 1234},
    }


def delivery_headers(**extra):
    """Headers for a reviewable delivery; each call gets a unique X-GitHub-Delivery."""
    return {
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": str(uuid.uuid4()),
        **extra,
    }


def test_health_check(client):
    """GET /health should return 200 with healthy status."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["service"] == "pr-reviewer-agent"
    assert "environment" in data


def test_webhook_pr_opened_returns_202(client):
    """
    POST /api/v1/webhook with a pull_request.opened payload should return 202.
    Signature check is skipped because GITHUB_WEBHOOK_SECRET is not set in test env.
    """
    payload = reviewable_payload()
    response = client.post(
        "/api/v1/webhook",
        content=json.dumps(payload),
        headers=delivery_headers(**{"Content-Type": "application/json"}),
    )
    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "accepted"
    assert data["pr_number"] == 42
    assert data["repo"] == "test-owner/test-repo"


def test_webhook_uses_review_service_and_persists_result():
    class ReviewService:
        async def review(self, request):
            return SimpleNamespace(
                review_id="webhook-review-123",
                started_at=datetime.now(timezone.utc),
                request=request,
                detector_response=None,
                findings=[],
                failure=None,
                model_calls=0,
            )

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.review_service = ReviewService()
    app.state.review_store = InMemoryReviewStore()
    app.state.review_allowed_repositories = frozenset({(1234, "test-owner/test-repo")})

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/webhook",
            json=reviewable_payload(),
            headers=delivery_headers(),
        )

    assert response.status_code == 202
    persisted = asyncio.run(app.state.review_store.get_result("webhook-review-123"))
    assert persisted is not None
    assert persisted.request.repository == "test-owner/test-repo"
    assert persisted.request.installation_id == 1234
    assert persisted.request.pull_request_number == 42


def test_webhook_pr_synchronize_returns_202(client):
    """pull_request.synchronize (new commit) should also be accepted."""
    payload = {
        "action": "synchronize",
        "pull_request": {
            "number": 7,
            "title": "fix: null pointer",
            "base": {"sha": "a" * 40},
            "head": {"sha": "b" * 40},
        },
        "repository": {"full_name": "org/my-service"},
        "installation": {"id": 1234},
    }
    response = client.post(
        "/api/v1/webhook",
        content=json.dumps(payload),
        headers=delivery_headers(**{"Content-Type": "application/json"}),
    )
    assert response.status_code == 202
    assert response.json()["status"] == "accepted"


def test_webhook_ignored_event_returns_202_ignored(client):
    """
    A non-PR event (e.g., push) should return 202 with status:ignored.
    """
    payload = {"ref": "refs/heads/main", "repository": {"full_name": "org/repo"}}
    response = client.post(
        "/api/v1/webhook",
        content=json.dumps(payload),
        headers={"X-GitHub-Event": "push", "Content-Type": "application/json"},
    )
    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "ignored"


def test_webhook_pr_closed_is_ignored(client):
    """pull_request.closed should be ignored (we don't review closed PRs)."""
    payload = {
        "action": "closed",
        "pull_request": {"number": 99},
        "repository": {"full_name": "org/repo"},
    }
    response = client.post(
        "/api/v1/webhook",
        content=json.dumps(payload),
        headers={"X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
    )
    assert response.status_code == 202
    assert response.json()["status"] == "ignored"


def test_reviewable_webhook_validates_required_payload(client):
    response = client.post(
        "/api/v1/webhook",
        json={"action": "opened", "pull_request": {"number": 1}},
        headers={"X-GitHub-Event": "pull_request"},
    )
    assert response.status_code == 422


def test_webhook_rejects_invalid_json(client):
    response = client.post(
        "/api/v1/webhook",
        content="{",
        headers={"X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
    )
    assert response.status_code == 400


def test_webhook_requires_valid_signature_when_configured(client, monkeypatch):
    secret = "test-webhook-secret"
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", secret)
    body = json.dumps(reviewable_payload(number=43)).encode()

    missing = client.post(
        "/api/v1/webhook",
        content=body,
        headers={"X-GitHub-Event": "pull_request"},
    )
    assert missing.status_code == 401

    invalid = client.post(
        "/api/v1/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": "sha256=invalid",
        },
    )
    assert invalid.status_code == 401

    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    valid = client.post(
        "/api/v1/webhook",
        content=body,
        headers=delivery_headers(**{"X-Hub-Signature-256": f"sha256={signature}"}),
    )
    assert valid.status_code == 202
    assert valid.json()["status"] == "accepted"


def test_webhook_without_secret_fails_closed_by_default(client, monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", None)
    monkeypatch.setattr(settings, "ALLOW_UNSIGNED_WEBHOOKS", False)
    response = client.post(
        "/api/v1/webhook",
        content=json.dumps(reviewable_payload(number=44)),
        headers=delivery_headers(),
    )
    assert response.status_code == 503


def test_webhook_without_secret_is_accepted_only_with_explicit_opt_in(client, monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", None)
    monkeypatch.setattr(settings, "ALLOW_UNSIGNED_WEBHOOKS", True)
    response = client.post(
        "/api/v1/webhook",
        content=json.dumps(reviewable_payload(number=45)),
        headers=delivery_headers(),
    )
    assert response.status_code == 202


def test_webhook_non_ascii_signature_is_rejected_not_a_server_error(client, monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", "test-webhook-secret")
    response = client.post(
        "/api/v1/webhook",
        content=json.dumps(reviewable_payload(number=46)),
        headers=delivery_headers(**{"X-Hub-Signature-256": "sha256=caf\u00e9".encode("latin-1")}),
    )
    assert response.status_code == 401


def test_webhook_rejects_oversized_payload(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_WEBHOOK_BYTES", 10)
    response = client.post(
        "/api/v1/webhook",
        json=reviewable_payload(),
        headers={"X-GitHub-Event": "pull_request"},
    )
    assert response.status_code == 413


def _allowlist_app(allowed, calls):
    class ReviewService:
        async def review(self, request):
            calls.append(request)
            return SimpleNamespace(
                review_id=f"review-{len(calls)}",
                started_at=datetime.now(timezone.utc),
                request=request,
                detector_response=None,
                findings=[],
                failure=None,
                model_calls=0,
            )

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.review_service = ReviewService()
    app.state.review_store = InMemoryReviewStore()
    app.state.review_allowed_repositories = frozenset(allowed)
    return app


def _post(app, payload):
    with TestClient(app) as test_client:
        return test_client.post("/api/v1/webhook", json=payload, headers=delivery_headers())


def test_webhook_ignores_repository_not_in_allowlist():
    calls = []
    app = _allowlist_app({(1234, "other/repo")}, calls)

    response = _post(app, reviewable_payload())

    assert response.status_code == 202
    assert response.json()["status"] == "ignored"
    assert calls == []
    # No claim was recorded, so the same work is not blocked if the repo is allowed later.
    assert asyncio.run(
        app.state.review_store.claim_review("d", 1234, "test-owner/test-repo", 42, "b" * 40)
    )


def test_webhook_ignores_allowed_repository_under_another_installation():
    calls = []
    app = _allowlist_app({(9999, "test-owner/test-repo")}, calls)

    response = _post(app, reviewable_payload())

    assert response.json()["status"] == "ignored"
    assert calls == []


def test_webhook_empty_allowlist_ignores_everything():
    calls = []
    app = _allowlist_app(set(), calls)

    response = _post(app, reviewable_payload())

    assert response.json()["status"] == "ignored"
    assert calls == []


def test_webhook_allowlist_is_case_insensitive():
    calls = []
    app = _allowlist_app({(1234, "test-owner/test-repo")}, calls)
    payload = reviewable_payload()
    payload["repository"]["full_name"] = "Test-Owner/Test-Repo"

    response = _post(app, payload)

    assert response.json()["status"] == "accepted"
    assert len(calls) == 1


def test_webhook_duplicate_detection_ignores_repository_case():
    calls = []
    app = _allowlist_app({(1234, "test-owner/test-repo")}, calls)
    upper = reviewable_payload()
    upper["repository"]["full_name"] = "Test-Owner/Test-Repo"

    with TestClient(app) as test_client:
        first = test_client.post(
            "/api/v1/webhook", json=reviewable_payload(), headers=delivery_headers()
        )
        second = test_client.post("/api/v1/webhook", json=upper, headers=delivery_headers())

    assert first.json()["status"] == "accepted"
    assert second.json()["status"] == "duplicate"


def test_webhook_failure_log_omits_exception_text(client, monkeypatch, capsys):
    secret = "sk-secret-value-in-exception"

    class ReviewService:
        async def review(self, request):
            raise RuntimeError(secret)

    app = _allowlist_app({(1234, "test-owner/test-repo")}, [])
    app.state.review_service = ReviewService()

    _post(app, reviewable_payload())

    output = capsys.readouterr()
    logged = output.out + output.err
    assert "pr_review_failed_unexpectedly" in logged
    assert "RuntimeError" in logged
    assert secret not in logged
    assert "Traceback" not in logged
