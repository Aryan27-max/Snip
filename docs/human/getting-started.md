# Getting started

This page gets Snip running, walks you through your first company and your first short link, and shows "Login
with Snip" working with the example app, XYZ. Docker is the quickest way; running everything on your own machine
takes longer but is what you want for changing the code.

## 1. Run Snip

### With Docker

You need Docker with Compose, and nothing else: no `.env` file. The first start makes every secret itself and keeps
it in a Docker volume, so no secret is ever in the repository.

```bash
docker compose up --build     # the first build takes a few minutes
```

| What | Address |
|---|---|
| The web app | http://localhost:3000 |
| The API and its docs (Swagger) | http://localhost:8000/docs |
| Every email Snip sends (Mailpit) | http://localhost:8025 |

```bash
docker compose down           # stop; your data stays
docker compose down -v        # stop, and erase the data and the secrets
```

Every port is open on your own machine only (`127.0.0.1`). If one is already taken, for example by your own
Mailpit on 8025, move it: `SNIP_MAIL_PORT=8026 docker compose up --build`. The other three are `SNIP_WEB_PORT`,
`SNIP_API_PORT` and `SNIP_MQ_UI_PORT` (RabbitMQ's management page, 15672). Leave port 8001 free: the load lab
uses it.

### On your machine

The project is built and tested with Python 3.14, Postgres 18, Redis 8, RabbitMQ 4.4, Kafka 4.4 and Node 24
(the versions in the Docker images), plus [Mailpit](https://mailpit.axllent.org/) to catch emails. On a Mac:

```bash
brew install python@3.14 postgresql@18 redis rabbitmq kafka mailpit node
brew services start postgresql@18
brew services start redis
brew services start rabbitmq
brew services start kafka
brew services start mailpit
```

**Set up the services** (once):

- **Redis:** give it a password and keep it on your machine: `requirepass` and `bind 127.0.0.1 -::1` in
  `redis.conf`, then restart it.
- **RabbitMQ:** a user of its own and two vhosts, `snip` for the app and `snip_test` for the tests:

  ```bash
  rabbitmqctl add_vhost snip && rabbitmqctl add_vhost snip_test
  rabbitmqctl add_user snip '<a long random password>' && rabbitmqctl set_user_tags snip monitoring
  rabbitmqctl set_permissions -p snip snip '.*' '.*' '.*'
  rabbitmqctl set_permissions -p snip_test snip '.*' '.*' '.*'
  ```

- **Kafka:** in its `server.properties`, set `listeners=PLAINTEXT://127.0.0.1:9092,CONTROLLER://127.0.0.1:9093`
  and `auto.create.topics.enable=false` (Snip makes its own topic), then restart it.
- **Postgres:** make an empty database, for example `createdb snip`.

**Install Snip and fill in `.env`:**

```bash
python3.14 -m venv .venv && .venv/bin/pip install -r requirements-dev.lock   # the exact versions Snip is tested with
cp .env.example .env
.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(48))"   # a value for JWT_SECRET
```

In `.env`, change these and leave the rest:

| Setting | Put |
|---|---|
| `DATABASE_URL`, `MIGRATIONS_DATABASE_URL` | your own Postgres account and the new database, for now: `postgresql+asyncpg://YOUR_USER@localhost:5432/snip` |
| `JWT_SECRET` | the long random value from the command above |
| `REDIS_URL` | `redis://:YOUR_REDIS_PASSWORD@127.0.0.1:6379/0` |
| `RABBITMQ_URL` | `amqp://snip:YOUR_RABBITMQ_PASSWORD@127.0.0.1:5672/snip` |

**Build the database**, then switch the app to its own limited account:

```bash
.venv/bin/alembic upgrade head          # makes every table, step by step (22 migrations)
.venv/bin/python -m database.app_role   # gives snip_app a password and points DATABASE_URL at it
```

`snip_app` is an ordinary database account that row-level security applies to, so the app can only ever see one
company's rows at a time. The second command keeps a copy of your old `.env` in `backups/` and never prints the
password.

**Start Snip**, each in its own terminal:

```bash
.venv/bin/uvicorn main:app --reload --no-proxy-headers   # the API: http://localhost:8000/docs
.venv/bin/python -m worker                               # the worker: clicks, emails, notices, reports
cd frontend && npm install && npm run dev                # the web app: http://localhost:3000
```

Check that every part is up: `curl -s http://127.0.0.1:8000/health`. You want `"status": "ok"`, `"worker":
"running"`, RabbitMQ and Kafka `active`, and `"row_level_security": "on (as snip_app)"`. If something is off, see
[`troubleshooting.md`](troubleshooting.md).

The API's terminal shows every request it gets, including the one-time tokens of invite and reset links that people
open. Don't paste that output anywhere.

## 2. Your first company and link

1. **Sign up.** Open http://localhost:3000/signup and enter a company name, your name, a work email such as
   `you@example.com`, and a password. The password needs 12 characters or more, and can't be a common one or
   contain your name or the company's. The part after the `@` becomes your company's domain; free providers such
   as gmail.com can't start a company.
2. **Confirm it.** Snip emails you a 6-digit code. Open Mailpit (http://localhost:8025) and copy it into the page.
   It works for 10 minutes; 5 wrong tries lock it.
3. **You're the admin.** Admins run the company (people, Snip Cloud, the email and audit logs) but don't make
   links. So invite someone who will.
4. **Invite a coordinator.** In the admin console, open **Invite user**: a name, an address on your domain
   (`sam@example.com`), and the role Coordinator. The invite lands in Mailpit. Open its link in a private window
   (one browser holds one sign-in at a time) and choose a password.
5. **Make a workspace and a link.** As the coordinator, make a workspace under **Workspaces**, then a link under
   **Links**: pick the workspace and paste a destination such as `https://example.com`. Leave the code empty for
   a random 7-character one, or type your own.
6. **Open it.** The link's page shows its short address, for example `http://localhost:8000/aB3xK9q`. Open it and
   you land on the destination. A moment later the click shows in the link's stats.

The same browser may reuse a short link's redirect for up to 90 seconds without asking Snip, so opening it again
straight away may not add a click. Use another browser, or wait a little.

**More to try:** the link's QR code; inviting a Viewer and sharing the link with them; a PDF report under
**Reports**; **Notifications** in the sidebar. [`features.md`](features.md) explains each one.

## 3. Try Login with Snip

[XYZ](../../xyz/) is a small example app that signs people in with their Snip account. It runs on your machine
with Node, against either way of running Snip.

1. **Register the app in Snip.** As the admin or a coordinator, open **Snip Cloud** and make a new project: a name,
   the redirect address `http://localhost:3002/login/snip`, and the first person allowed in, tagged `admin` or
   `viewer`. Copy the client ID and the client secret. The secret is shown only this once.
2. **Set up XYZ.** Copy `xyz/.env.example` to `xyz/.env.local` and fill it in:

   | Setting | Put |
   |---|---|
   | `SNIP_ISSUER` | `http://localhost:3000/api` |
   | `SNIP_CLIENT_ID`, `SNIP_CLIENT_SECRET` | the values you copied |
   | `XYZ_SESSION_SECRET` | any long random string |

3. **Run it.** `cd xyz && npm install && npm run dev`, open http://localhost:3002, and press **Login with Snip**.
   Sign in to Snip if you aren't already, press **Allow**, and XYZ shows who you are.

Only the people on the project's list can sign in to XYZ; anyone else is told to ask the project's owner.

## 4. Optional extras

- **System health**, the page for the people who run Snip: set `OPS_COMPANY_DOMAIN` to your company's domain
  (`example.com`) in `.env` and restart the API and the worker, or start Docker with
  `OPS_COMPANY_DOMAIN=example.com docker compose up --build`. That company's admins then see it.
- **Sign in with Google** needs an OAuth client from Google Cloud (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`) and
  an `https` address for Google to send people back to ([`../agent/config.md`](../agent/config.md)).

## 5. Run the tests

```bash
.venv/bin/pytest        # the backend: needs Postgres, Redis, RabbitMQ (vhost snip_test) and Kafka running
cd xyz && npm test      # XYZ's checks of Snip's ID tokens
```

The backend tests make their own throwaway database and never touch yours. Don't run them while a load-lab drill
runs: both use the vhost `snip_test`. GitHub runs them too, with the web app's lint and build, on every push to
`main` and every pull request ([`../agent/testing.md`](../agent/testing.md), "CI"). The browser tests run against
the Docker stack:

```bash
INVITE_RESEND_SECONDS=1 docker compose up --build -d
cd e2e && npm install && npx playwright install chromium && npx playwright test
```

## Next

- [`architecture.md`](architecture.md): how the parts fit together.
- [`features.md`](features.md): what each role can do, and every feature.
- [`troubleshooting.md`](troubleshooting.md): when something doesn't work.
