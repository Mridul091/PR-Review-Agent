# PR Reviewer Agent

A FastAPI service that accepts GitHub pull-request webhooks and prepares repository changes for an AI-assisted review pipeline.

The current service provides secure webhook ingestion, GitHub App authentication, paginated PR-file retrieval, bounded diff parsing, a Python-focused LLM reviewer, and SQLite-backed review result storage. LangGraph, RAG, durable background job recovery, and GitHub publishing are planned in [ROADMAP.md](ROADMAP.md).

## Current flow

```text
GitHub webhook                      POST /api/v1/reviews
  -> streaming size limit             -> bearer token + repository allowlist
  -> HMAC-SHA256 verification         -> inline review
  -> payload validation               |
  -> background review task           |
         \___________________________/
                      |
                ReviewService
  -> verify PR metadata and commit SHAs
  -> fetch and budget the Python diff
  -> bug detector (LLM_PROVIDER: fake or groq)
  -> validate findings against diff paths and lines
  -> SQLite-persisted review result

GitHub client
  -> installation-scoped authentication
  -> PR metadata with target/head repository identity
  -> paginated file metadata or bounded raw diff
  -> normalized files, hunks, and old/new line numbers
```

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) for dependency management
- A GitHub App for live GitHub requests

## Setup

```bash
cp .env.example .env
make install   # uv sync: creates .venv from uv.lock, including dev tools
make hooks     # optional: install pre-commit hooks
make dev
```

The API runs at `http://localhost:8000`. OpenAPI documentation is available at `/docs`, and `GET /health` reports basic service configuration.

Configure these values in `.env`:

| Variable | Purpose |
|---|---|
| `ENVIRONMENT` | `development`, `test`, or `production` |
| `GITHUB_APP_ID` | GitHub App identifier |
| `GITHUB_PRIVATE_KEY_PATH` | Path to the GitHub App PEM key |
| `GITHUB_WEBHOOK_SECRET` | HMAC secret; mandatory in production |
| `ALLOW_UNSIGNED_WEBHOOKS` | `true` lets webhooks through when no secret is set; local development only, rejected in production; defaults to `false` |
| `REVIEW_API_TOKEN` | Bearer token for the review API |
| `REVIEW_REPOSITORY_ACCESS` | JSON mapping installation IDs to target repositories the service will review, through both the review API and the webhook; defaults to no access, and a startup warning is logged when empty |
| `MAX_PR_FILES` | Maximum files accepted in one review |
| `MAX_DIFF_BYTES` | Maximum aggregate diff bytes |
| `MAX_REVIEW_CONTEXT_CHARS` | Maximum formatted Python diff context sent to the model; oversize reviews return a rejected result without calling the model |
| `MAX_MODEL_ATTEMPTS` | Total model attempts including transient retries (default 2, maximum 3); one elapsed-time limit covers all attempts |
| `MAX_PATCH_BYTES` | Maximum patch bytes for one file |
| `MAX_WEBHOOK_BYTES` | Maximum webhook request body |
| `GITHUB_REQUEST_TIMEOUT_SECONDS` | Timeout for each GitHub HTTP request |
| `LLM_PROVIDER` | `fake` for deterministic local/test responses or `groq` for real model calls; `fake` is rejected in production |
| `LLM_MODEL` | Model name passed to the selected provider |
| `GROQ_API_KEY` | Required only when `LLM_PROVIDER=groq` |
| `DATABASE_URL` | File-backed SQLite database URL for persisted review results (default: `sqlite:///./pr_reviewer.db`; `:memory:` is unsupported) |

Never commit `.env`, private keys, or API credentials.

## Review API authorization

Authentication is deny-by-default: every route requires the bearer token unless it is in the public list in `src/middleware/auth.py` (`/health`, API docs, and the webhook, which verifies an HMAC signature instead). A new route is protected until someone deliberately makes it public.

Set `REVIEW_REPOSITORY_ACCESS='{"1234":["owner/repo"]}'` for a GitHub App installation ID and target repository. `POST /api/v1/reviews` requires `Authorization: Bearer <REVIEW_API_TOKEN>` and authorizes both the supplied `installation_id` and `repository` before any review work starts. `GET /api/v1/reviews/{review_id}` rechecks access against the stored review; unauthorized or unknown IDs return 404. Repository names are case-insensitive. Missing or empty allowlists deny all review requests. The same allowlist gates the webhook: `pull_request` events for a repository or installation not listed are acknowledged with `202` and `status: ignored`, and no review or claim is created, so an empty allowlist means the webhook reviews nothing. This single-token configuration gives every token holder the same access; it does not establish separate user identities. Review results are persisted in SQLite and survive application restarts. Background execution itself is not durable: work in progress can be lost if the process exits. The review response includes typed `failures` for GitHub ingestion, malformed model output, provider timeouts, and exhausted retries. Only transient model errors are retried; `MAX_MODEL_ATTEMPTS` and one overall model deadline bound those calls. Failed reviews do not publish to GitHub.

## GitHub webhook

Configure the GitHub App to send pull-request events to:

```text
POST /api/v1/webhook
```

The service schedules reviews for `opened`, `synchronize`, and `reopened`. Other event/action combinations return an `ignored` response. Reviewable payloads must contain:

- `action`
- `repository.full_name`
- `pull_request.number`
- `pull_request.base.sha` and `pull_request.head.sha`
- `installation.id`

In production, application startup fails when `GITHUB_WEBHOOK_SECRET` is absent. In every environment, webhooks are rejected with `503` when no secret is set, unless `ALLOW_UNSIGNED_WEBHOOKS=true` is set explicitly (local development only; production refuses to start with it).

## Validation

```bash
make check         # lint, format check, type check, tests (same as CI)
make test          # tests with coverage
make lint          # ruff check
make format        # ruff format + safe lint fixes
make typecheck     # pyright
```

GitHub Actions runs the same checks plus gitleaks secret scanning on every push to `main` and every pull request. Pre-commit hooks run ruff, pyright, gitleaks, and basic file hygiene checks before each commit. Dependabot proposes weekly dependency and Actions updates.

Diff fixtures cover added, modified, deleted, renamed, binary, empty, multi-hunk, header-like source content, and oversized input behavior. GitHub client tests use an in-process mock transport and never call GitHub.

## Current limitations

- Webhook-triggered reviews run in FastAPI background tasks; queued/in-progress work is not recoverable after a process restart.
- SQLite stores completed review results, but webhook delivery/review idempotency is not implemented.
- Missing GitHub `patch` fields are surfaced as unavailable because GitHub does not reliably distinguish binary content from omitted large patches in that response.
- No findings are published to GitHub yet.
- RAG, evaluations, and LangGraph orchestration remain future milestones.

## Project status

Milestones 1 and 2 of [ROADMAP.md](ROADMAP.md) are complete. See [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md) for the current status snapshot and next steps.
