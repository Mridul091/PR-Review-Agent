# Security Audit

Audit of the codebase on October 31, 2026. Read-only review of the API, auth, webhook, GitHub client, config, store, reviewer prompt, and CI. Findings 1 and 2 were confirmed by running code; the rest are from reading it. Nothing has been fixed yet.

## Scope and gaps

- Not covered: `.env` contents (git confirms `.env`, `src/.env` and `pr_reviewer.db` are ignored and untracked, but values were not read), dependency vulnerability scanning (`pip-audit` was not run), and tests, evals and fixtures.
- Prompt injection and output handling for published comments belong to the threat model (`docs/threat-model.md`, not yet written) and to roadmap milestone 7.

## Findings

Status key: `[ ]` open, `[x]` fixed.

### High

- [x] **1. Non-ASCII credentials cause a 500 (confirmed).** Fixed on `fix/webhook-fail-closed`.
  - Where: `src/middleware/auth.py:47` (bearer token) and `src/api/middleware.py:73` (webhook signature).
  - Problem: `hmac.compare_digest` raises `TypeError` when given a `str` with a non-ASCII character. A bearer token or `X-Hub-Signature-256` value containing `é` returns 500 instead of 401. The webhook case happens before authentication.
  - Fix: compare bytes (encode both sides), or catch the error and return 401.
  - Test: one test per endpoint sending a non-ASCII header, expecting 401.

- [x] **2. Webhook verification is off if `ENVIRONMENT` is not set.** Fixed on `fix/webhook-fail-closed` with `ALLOW_UNSIGNED_WEBHOOKS`.
  - Where: `src/config.py:26` (default `"development"`), `src/api/middleware.py:44-52` (skips verification in `development` and `test`), `src/config.py` validator (requires secrets only when `production`).
  - Problem: a deployment that forgets `ENVIRONMENT=production` runs with unauthenticated webhooks, CORS `*`, and no required secrets. Anyone can post a payload and cause GitHub fetches and LLM spend.
  - Fix: default to `production`, or require `ENVIRONMENT` to be set explicitly; refuse to start without `GITHUB_WEBHOOK_SECRET` unless `ENVIRONMENT` was explicitly set to `development`.
  - Test: settings validation fails when the secret is missing and the environment was not explicitly set.

### Medium

- [x] **3. Webhook ignores the repository allowlist.** Fixed: the webhook applies the same `(installation_id, repository)` check before claiming, and ignores others with 202.
  - Where: `src/api/webhooks.py`.
  - Problem: `REVIEW_REPOSITORY_ACCESS` protects only `/api/v1/reviews`. The webhook reviews any repository from any installation of the app, so anyone who can install the app can drive LLM and API spend.
  - Fix: apply the same `(installation_id, repository)` check before claiming a delivery; ignore (200/202) events for repositories that are not allowed.

- [x] **4. Webhook body is read in full before the size limit applies.** Fixed: `BodySizeLimitMiddleware` counts bytes as they stream and returns 413 once over `MAX_WEBHOOK_BYTES`. A reverse-proxy body cap is still advisable.
  - Where: `src/api/middleware.py:30-41`.
  - Problem: `Content-Length` is checked, but a request without it (chunked) is fully read by `await request.body()` before the length check. This is pre-authentication memory use.
  - Fix: enforce the limit while streaming the body, and add a body-size cap at the reverse proxy.

- [x] **5. Auth fails open for new routes.** Fixed: every route needs the bearer token except an explicit public list in `AuthenticationMiddleware`.
  - Where: `src/middleware/auth.py:21-36`.
  - Problem: only `/api/v1/reviews*` is protected; everything else is public by default, so a new route is unauthenticated unless someone remembers to add it.
  - Fix: invert to deny by default, with an explicit public list (`/health`, webhook, and docs outside production).

- [x] **6. `logger.exception` can leak exception content.** Fixed: the handler logs the exception class name only.
  - Where: `src/api/webhooks.py`, `pr_review_failed_unexpectedly`.
  - Problem: `reviewer.py` deliberately drops exception text (SDK errors can contain credentials or payloads), but `logger.exception` logs the full traceback and message for anything that reaches this handler.
  - Fix: log the exception class only.

### Low

- [ ] **7. Repository name pattern is too loose.** `src/review/schemas.py` and `src/api/webhooks.py` use `^[^/\s]+/[^/\s]+$`, which accepts `?`, `#`, `%` and `..` and is interpolated into GitHub API URLs. Not exploitable today (signed webhook, allowlisted API). Tighten to GitHub's charset.
- [ ] **8. `get_file_content` uses an unvalidated `file_path` in the URL** (`src/github/client.py`). Unused today; validate and percent-encode before RAG calls it.
- [ ] **9. Information disclosure.** `/health` returns environment and model name; `/docs`, `/redoc`, `/openapi.json` are public in every environment. Disable docs in production and trim `/health`.
- [ ] **10. Runtime defaults.** `HOST` defaults to `0.0.0.0`; CORS is `*` with credentials in development.
- [ ] **11. No rate limiting.** `POST /reviews` runs a model call inline; the webhook queues work per delivery. A leaked token or delivery flood means unbounded LLM cost.
- [ ] **12. Single shared bearer token.** The principal's subject is the constant `review-api-client`: no per-caller identity, revocation, or audit trail.
- [ ] **13. CI actions pinned by tag, not commit SHA** (`actions/checkout@v4`, `astral-sh/setup-uv@v6`, `gitleaks/gitleaks-action@v2`). Pin to SHAs and let Dependabot update them.
- [ ] **14. No data retention policy** for `pr_reviewer.db`, which stores findings about private source code.

## Already good

- SQL is parameterized; the only interpolated statement is the integer constant in `PRAGMA user_version`.
- Webhook signatures use HMAC-SHA256 with constant-time comparison, checked before parsing; payloads are validated with Pydantic.
- Secrets come from the environment and are validated at startup. Review IDs are UUID4. Access-denied review lookups return 404, not 403.
- The prompt treats repository text as untrusted; diff lines carry a `+ [old->new]` prefix so file content cannot forge section markers; PR titles and bodies are not sent to the model.
- Model output is schema-validated and checked against real diff paths and lines. Input size, file-count and patch limits exist.
- Gitleaks runs in pre-commit and CI; Dependabot is enabled; CI permissions are `contents: read`.

## Suggested order

1. Findings 1 and 2, each with a test.
2. Findings 3 and 4.
3. Findings 5 and 6.
4. Low findings in one hardening pass; write `docs/threat-model.md` from this list.
5. Run `pip-audit` (or `uv` equivalent) and add the result here.
