# Snip — Alpha Authentication

Multi-tenant authentication for **Snip**, built with FastAPI, Postgres and Next.js.
Companies sign up by email domain, invite their team with magic links, and sign in with a password plus an
emailed one-time code or with Google. Snip is also an **OpenID Connect provider**: other apps can offer
"Login with Snip", registered through the Snip Cloud console. `xyz/` is a small example app that uses it.

## Features

- **Companies by email domain**: one company per domain, with a workspace admin and three more roles (maintainer, user, viewer)
- **Invites by magic link**: single-use, hashed, expiring links; the invitee sets a password and gets a company email
- **Two-step sign-in**: password, then a 6-digit code by email (limited attempts, resend cooldown)
- **Forgot password**: emailed single-use reset link, plus a "password changed" notice
- **Sign in with Google**: OIDC authorization code flow with PKCE, state and nonce
- **Role-based access**: `require_roles` on the API, the same rules in the UI
- **Login with Snip (OIDC provider)**: discovery, JWKS, authorize page with consent, token endpoint, RS256 ID tokens
- **Snip Cloud**: register apps, rotate the client secret, manage redirect URIs and members
- **Uniform errors**: every failure is `{status_code, error, message}`

## Architecture

```mermaid
flowchart LR
    B["Browser"] --> FE["Snip frontend<br/>Next.js :3000"]
    FE -- "/api/* rewrite" --> API["FastAPI :8000"]
    API --> DB[("Postgres<br/>alpha_auth")]
    API -- SMTP --> MP["Mailpit :1025 / :8025"]
    API -- "OIDC" --> G["Google"]
    API -. "signs ID tokens" .-> K[["keys/ RSA key"]]
    X["XYZ app<br/>Next.js :3002"] -- "authorize redirect" --> FE
    X -- "token, JWKS" --> API
    N["ngrok (optional)"] --> FE
```

The backend is layered: `routes/` checks input and replies, `services/` holds the logic, `database/` holds the
models, and `middleware/` handles auth, errors and logging. Schema changes live in `alembic/versions/`.

## Flows

### Two-step sign-in

```mermaid
sequenceDiagram
    actor U as User
    participant FE as Frontend
    participant API as FastAPI
    participant M as Mailpit
    U->>FE: company email + password
    FE->>API: POST /auth/login
    API->>API: check password (bcrypt)
    API->>M: 6-digit code (stored as HMAC)
    API-->>FE: code sent
    U->>FE: code
    FE->>API: POST /auth/login/verify
    API-->>FE: JWT (role, tenant)
    FE->>API: GET /auth/me (Bearer)
```

### Onboarding with a magic link

```mermaid
flowchart LR
    A["Admin registers company<br/>POST /companies/register"] --> L["Invite link emailed<br/>(token stored hashed)"]
    I["Admin invites teammate<br/>POST /invites"] --> L
    L --> O["Open link<br/>GET /auth/activate"]
    O --> P["Set password<br/>POST /auth/activate"]
    P --> W["Welcome email with<br/>company email"]
    W --> S["Sign in"]
```

### Login with Snip (authorization code + PKCE)

```mermaid
sequenceDiagram
    actor U as User
    participant X as XYZ app
    participant S as Snip
    X->>X: make state, nonce, PKCE verifier
    X->>S: redirect to /oauth/authorize (challenge S256)
    U->>S: sign in, Allow
    S-->>X: redirect /login/snip?code&state
    X->>X: check state
    X->>S: POST /api/oauth/token (code, secret, verifier)
    S->>S: check secret, PKCE, single-use code
    S-->>X: RS256 ID token
    X->>S: GET JWKS (cached)
    X->>X: verify signature, iss, aud, exp, nonce
    X-->>U: signed in
```

## Quick start

Requirements: Python 3.12+, Node 20+, Postgres 16, [Mailpit](https://mailpit.axllent.org/).

```bash
# Backend
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env               # fill in DATABASE_URL, JWT_SECRET, Google keys
.venv/bin/alembic upgrade head
.venv/bin/uvicorn main:app --reload        # http://localhost:8000/docs

# Frontend
cd frontend && npm install && npm run dev  # http://localhost:3000

# Example app (optional)
cd xyz && cp .env.example .env.local && npm install && npm run dev   # http://localhost:3002
```

Mail is caught by Mailpit at http://localhost:8025. For "Login with Snip", create a project in Snip Cloud
(`/cloud`), add the redirect URI `http://localhost:3002/login/snip`, and put the client ID and secret in
`xyz/.env.local`. `SNIP_ISSUER` must equal `APP_BASE_URL` + `/api`.

## Configuration

All settings come from `.env` (see `.env.example`). The main ones:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection (asyncpg) |
| `JWT_SECRET`, `TOKEN_MINUTES` | Session token signing and lifetime |
| `SMTP_*` | Outgoing mail (Mailpit locally) |
| `OTP_*`, `RESET_*`, `INVITE_*` | Code and link lifetimes, attempts and cooldowns |
| `APP_BASE_URL` | Public address; links in emails and the OIDC issuer |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Sign in with Google |

`.env`, `keys/` and `backups/` are git-ignored.

## Project layout

```text
main.py, config.py     app setup and settings
routes/                API endpoints (auth, invites, companies, users, password, google, oidc, cloud, oauth)
services/              logic: OTP, magic links, mail, Google OIDC, signing keys, OAuth authorize/token
database/              async engine and SQLAlchemy models
middleware/            auth (hashing, JWT, roles), errors, logging
alembic/versions/      migrations 0001–0005
templates/             email and link pages
tests/                 pytest suite (throwaway database per run)
frontend/              Snip web app (Next.js)
xyz/                   example app using Login with Snip
```

## Tests

```bash
.venv/bin/pytest          # backend: creates and drops a temporary database
cd xyz && npm test        # XYZ: ID token and signed-cookie checks
```

The suites focus on attacks: wrong redirect URIs, PKCE mismatch, reused or expired codes, other companies' data,
forged tokens and cookies.
