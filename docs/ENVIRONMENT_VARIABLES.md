# ExamProctor — Environment Variables Reference

This document provides a comprehensive specification of all environment variables supported by the ExamProctor platform (`core/config.py`).

## 1. Core Application Configuration

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `ENVIRONMENT` | string | `development` | **YES** | Target environment: `development`, `staging`, `production`, or `testing`. Controls validation strictness. |
| `APP_NAME` | string | `ExamProctor API` | No | Platform display name in OpenAPI schema and notification headers. |
| `DEBUG` | boolean | `False` | No | Enables debug stack traces in errors. Must be `False` in production. |
| `API_V1_PREFIX` | string | `/api/v1` | No | Global URL route prefix for version 1 REST APIs. |
| `PORT` | integer | `10000` | No | Port bound by `python main.py` and by the proctoring service entrypoint (`10001` there). Ignored when you start uvicorn directly with `--port`. |
| `TESTING` | string | *(unset)* | No | Set to `1` in the test harness. Disables the startup table-creation and migration pass so tests control the schema themselves. |

---

## 2. Security & Authentication

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `SECRET_KEY` | string | *(dev key)* | **YES** | 256-bit cryptographic signing key for JWT tokens. In production, default raises fatal error. |
| `ALGORITHM` | string | `HS256` | No | JWT signing algorithm. Standard: `HS256`. |
| `ACCESS_TOKEN_EXPIRE_MINUTES`| integer | `120` | No | Access token validity duration in minutes. Revocation (below) covers the stolen-token case; a shorter lifetime with a refresh token is a known open item. |
| `WS_TICKET_TTL_SECONDS` | integer | `60` | No | Lifetime of a single-use WebSocket ticket issued by `POST /api/ws-ticket`. |
| `WS_ALLOW_QUERY_TOKEN` | boolean | `false` | No | Allows the legacy `?token=` WebSocket handshake. Off because it writes a session token into access logs; turn it on only for an old client. |
| `CORS_ORIGINS` | string / list | `*` | **YES** | Comma-separated list of allowed frontend origins. Wildcard `*` rejected in production. |

---

## 3. Database & Connection Pooling

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `DATABASE_URL` | string | *(sqlite)* | **YES** | Full PostgreSQL connection URI: `postgresql://user:pass@host:5432/dbname`. |
| `WEB_CONCURRENCY` | integer | `1` | No | Worker processes per instance. Also feeds the pool arithmetic below and the Gunicorn `-w` value in the image. |
| `DB_MAX_CONNECTIONS` | integer | *(unset)* | Recommended | The database's connection budget. When set, `DB_POOL_SIZE = max(2, DB_MAX_CONNECTIONS // WEB_CONCURRENCY - DB_MAX_OVERFLOW - 2)`. On Neon's free tier this is the number that matters. |
| `DB_POOL_SIZE` | integer | `5` (or derived) | No | Persistent connections per worker. The old default of 20 meant 4 workers x (20 + 10) = 120 connections against a free-tier database. |
| `DB_MAX_OVERFLOW` | integer | `5` | No | Additional transient connections per worker. |
| `DB_POOL_TIMEOUT` | integer | `10` | No | Seconds to wait for a connection before failing. Lower than before so exhaustion fails fast instead of hanging 30s. |
| `DB_POOL_RECYCLE` | integer | `1800` | No | Seconds after which a connection is closed and re-established (prevents stale TCP sockets). |
| `DB_POOL_PRE_PING`| boolean | `True` | No | Tests connections with a ping query before checkout to handle remote disconnects. |

---

## 4. Redis & Caching

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `REDIS_URL` | string | `redis://localhost:6379/0` | Recommended | Redis connection URI. Backs the cache, the rate-limit buckets (when `RATE_LIMIT_STORAGE_URI` is unset), the proctoring bus, the maintenance flag and the token denylist. Without it those are per process. |
| `RATE_LIMIT_STORAGE_URI` | string | `REDIS_URL` in production | Recommended | Where slowapi keeps its buckets. `memory://` means each worker has its own budget. |
| `SINGLE_INSTANCE` | boolean | `true` | No | Declares that this deployment runs one instance (and one worker). When `false` in production, `core/runtime_checks.py` refuses to start unless the rate limiter and proctoring bus are shared. |
| `REDIS_PASSWORD` | string | `None` | If Auth req | Authentication password for Redis server / cluster. |
| `REDIS_TIMEOUT` | integer | `2` | No | Redis connection and command timeout in seconds. |
| `CACHE_TTL_DEFAULT`| integer | `300` | No | Default expiration time in seconds for cached queries and sessions (5 minutes). |

---

## 5. Background Worker & Scheduled Tasks

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `WORKER_POLL_INTERVAL` | integer | `30` | No | Sleep interval in seconds between background worker job execution loops. |
| `AUTO_FINALIZE_GRACE_MINUTES` | integer | `5` | No | Grace period in minutes after exam end time before worker automatically finalizes unsubmitted sessions. |

---

## 6. Email & Notifications (SMTP)

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `SMTP_HOST` | string | `smtp.example.com` | If Email req | Outgoing SMTP mail server hostname. |
| `SMTP_PORT` | integer | `587` | If Email req | SMTP port (typically `587` for TLS / STARTTLS, `465` for SSL). |
| `SMTP_USER` | string | `None` | If Email req | Username for SMTP authentication. |
| `SMTP_PASSWORD` | string | `None` | If Email req | Password for SMTP authentication (sensitive). |
| `SMTP_FROM_EMAIL`| string | `noreply@examproctor.com` | If Email req | Sender address appearing on automated notification emails. |

---

## 7. External Integrations

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `SERVICENOW_INSTANCE_URL` | string | `None` | Optional | Base URL for ServiceNow grade export sync. |
| `SERVICENOW_CLIENT_ID` | string | `None` | Optional | OAuth Client ID for ServiceNow integration. |
| `SERVICENOW_CLIENT_SECRET` | string | `None` | Optional | OAuth Client Secret for ServiceNow integration (sensitive). |
| `AI_QUESTION_GEN_API_KEY` | string | `None` | Optional | API key for external LLM-driven question bank authoring (sensitive). |

---

## 7a. Migrations, Observability, Email and Worker

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `MIGRATIONS_ON_STARTUP` | boolean | `true` | No | Run the additive migration step in the application lifespan, under an advisory lock. Set `false` when the host runs `python -m migrations.run_migrations upgrade` as a release command. A failure stops the process. |
| `MIGRATION_ALLOW_PRODUCTION` | boolean | *(unset)* | For CLI runs | Explicit consent for a CLI migration against `ENVIRONMENT=production`. The boot path does not need it. |
| `MIGRATION_BOOTSTRAP_SCHEMA` | boolean | *(unset)* | No | Lets a production host build an empty database from the ORM. Off by default so a production schema always has migration history. |
| `ALLOW_DOCS` | boolean | `false` in production | No | Re-enables `/docs`, `/redoc` and `/openapi.json`, which are off in production. |
| `ALLOWED_HOSTS` | string | `*.onrender.com` etc. in production | Recommended | Comma-separated hosts for `TrustedHostMiddleware`. `*` disables the check. In production the deployed host and `*.onrender.com` are allowed by default. |
| `SENTRY_DSN` | string | *(unset)* | No | Enables Sentry error reporting (no PII, traces sampled at `SENTRY_TRACES_SAMPLE_RATE`). |
| `SENTRY_TRACES_SAMPLE_RATE` | float | `0.1` | No | Trace sampling rate when Sentry is on. |
| `LOG_LEVEL` | string | `INFO` | No | Root log level; one format for the whole app. |
| `SLOW_QUERY_MS` | integer | `200` | No | Statements at or above this are logged and counted in `/metrics`. |
| `CSP_ALLOW_UNSAFE_EVAL` | boolean | `true` | No | Keeps `'unsafe-eval'` in the CSP for the TensorFlow.js phone-detection build. Set `false` once that path stops evaluating code. |
| `MAIL_SERVER` / `MAIL_PORT` / `MAIL_TLS` / `MAIL_SSL` | string / int / bool | `smtp.gmail.com` / `587` / `true` / `false` | No | SMTP endpoint. The legacy email path no longer hardcodes these. |
| `SMTP_TIMEOUT_SECONDS` | integer | `10` | No | Socket timeout for every SMTP connection. |
| `MOCK_EMAIL` | boolean | `true` outside production | No | When on, no mail leaves the process and the send reports success. Honoured by every email path now. |
| `FINALIZATION_BATCH` | integer | `200` | No | Attempts the worker finalizes per cycle (was a hard 20). |
| `FINALIZATION_LOOKBACK_DAYS` | integer | `7` | No | How far back the worker looks for exams whose window closed. |

---

## 8. Bootstrap & Seeding

| Variable | Type | Default | Required in Prod | Description |
| :--- | :--- | :--- | :--- | :--- |
| `SUPER_ADMIN_EMAIL` | string | `None` | On first install | Address for the first Super Admin created by `scripts/seed_super_admin.py`. The public registration form only creates students, so this account is the only way into a fresh install. |
| `SUPER_ADMIN_NAME` | string | `Platform Super Administrator` | No | Display name for that account. |
| `SUPER_ADMIN_PASSWORD` | string | `None` | On first install | Password for that account when running with `--non-interactive` (sensitive). Omit it to be prompted with `getpass`. |


## 9. Safe Configuration Inspection

To inspect the runtime configuration without leaking sensitive credentials, use `get_sanitized_config()`:
```python
from core.config import get_sanitized_config
import pprint
pprint.pprint(get_sanitized_config())
```
All passwords, secrets, and auth tokens are automatically masked (e.g. `******`).
