# Troubleshooting

Problems people hit when setting Snip up or trying it, and what to do. Start with the health check: it names the
part that's down.

```bash
curl -s http://127.0.0.1:8000/health
```

| `/health` says | Means |
|---|---|
| answers 503 | Postgres or Redis can't be reached (see below) |
| `"worker": "not running"` | Start it: `.venv/bin/python -m worker`. Clicks, emails and notices wait until you do |
| `"rabbitmq": "not reachable"` or `"kafka": "not reachable"` | That broker is down or its address is wrong. Redirects keep working meanwhile |
| `"row_level_security": "OFF …"` | The app connects as the tables' owner. Run `.venv/bin/python -m database.app_role` and restart |
| `outbox_waiting` keeps growing | Events can't reach RabbitMQ: RabbitMQ or the worker is down |
| `click_queue` keeps growing | Clicks wait in Kafka: the worker is down or behind |
| `limit_checks_skipped` above 0 | Redis answered too slowly for some rate-limit checks |

## Starting up

**`SyntaxError`, or errors about the Python version.** You ran the system `python3`, which is too old. Use the
project's own: `.venv/bin/python`, `.venv/bin/pytest`, `.venv/bin/alembic` (Python 3.14).

**`KeyError: 'DATABASE_URL'` or `KeyError: 'JWT_SECRET'`.** Snip can't start without these two. Copy
`.env.example` to `.env` and fill them in ([`getting-started.md`](getting-started.md)).

**`alembic upgrade head` fails with "database … does not exist".** Make it first: `createdb snip`, and use that
name in `.env`. Alembic connects with `MIGRATIONS_DATABASE_URL`, the tables' owner, which must be allowed to create
roles (your own Homebrew Postgres account is).

**The health check answers 503.** Postgres or Redis can't be reached. Check they're running
(`brew services list`) and that `DATABASE_URL` and `REDIS_URL` are right, including Redis's password.

**The API log says "Couldn't set up rabbitmq at start-up".** Check `RABBITMQ_URL`, and that the user and the vhost
exist and the user has rights on it (`rabbitmqctl list_vhosts`, `rabbitmqctl list_permissions -p snip`). The
built-in `guest` account isn't used.

**Kafka was started after the API and the worker.** They create the `clicks` topic only when they start, so
restart the worker once Kafka is up; until the topic exists, clicks wait in the API's memory. Kafka must have
`auto.create.topics.enable=false`: Snip makes its topics itself, with the right settings.

**"Address already in use".** Another program has the port: your own Mailpit (8025), RabbitMQ's management page
(15672), or another API or web app (8000, 3000). Stop it, or move Docker's ports with `SNIP_WEB_PORT`,
`SNIP_API_PORT`, `SNIP_MAIL_PORT` and `SNIP_MQ_UI_PORT`.

## Signing up and signing in

**"use your work email: free addresses like gmail.com can't start a company".** A company is identified by its
email domain, so it needs one of its own. On your machine a made-up work domain such as `example.com` works:
every email goes to Mailpit anyway.

**"Your company is already on Snip. Ask your admin to send you an invite."** That domain already has a company.
People join only by invite, from one of its admins.

**No email arrives.** Look in Mailpit (http://localhost:8025): Snip never sends real mail on your machine. If it
isn't there, check that the worker is running and Mailpit is up. The admin's **Email log** shows every email and
whether it was sent, is waiting for a retry, or failed. A failed one has **Retry**.

**The code is refused.** A code works once, for 10 minutes, and only for what it was sent for. A wrong, old or used
code gets the same answer, on purpose. After 5 wrong tries the code is locked: ask for a new one (after a minute).

**"Too many requests" (429).** Each email may try to sign in 5 times, and each IP address 20 times, in 15 minutes.
Wait the time the message gives.

**Sign-in answers 503 with `RATE_LIMIT_UNAVAILABLE`.** Redis is down. Sign-in is refused until it's back, because
its limits can't be counted.

**Signed out without asking.** A session lasts 12 hours at most, and ends after 30 minutes without use. A password
reset, "Sign out everywhere", or an admin disabling you also ends it.

**An invite link says it was replaced.** The admin sent the invite again, and only the newest link works. Use the
latest email.

**The invite is refused with `WRONG_DOMAIN`.** Everyone in a company has an address on its domain.

**As the admin, I can't find Links or Workspaces.** That's by design: admins run the company, and coordinators run
the links. Invite a coordinator ([`getting-started.md`](getting-started.md), step 2).

**Google sign-in answers 503 with `GOOGLE_NOT_CONFIGURED`.** Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`
from your own Google Cloud OAuth client. Google only signs in people who already have an account.

## Links and clicks

**A click doesn't show in the stats.** The worker saves clicks: check that it's running. A moment's delay is
normal.

**Opening a link again doesn't add a click.** A short link's redirect may be reused by the same browser for up to
90 seconds without asking Snip, so a quick second visit never reaches it. Also never counted: `HEAD` requests
(`curl -I`) and link-preview bots, such as WhatsApp's or Slack's.

**No countries in the stats.** Snip learns the country from a header that a proxy or CDN in front of it adds
(`COUNTRY_HEADER`). Without one, clicks have no country.

**The custom code is refused.**

| Error | Means |
|---|---|
| `ALIAS_INVALID` | Letters, digits and hyphens only, not starting or ending with a hyphen, up to 40 characters |
| `SHORT_ALIAS_COORDINATOR_ONLY` | Codes under 4 characters are for coordinators, in a workspace they coordinate |
| `ALIAS_RESERVED` | A word Snip uses itself, such as `links` or `health` |
| `ALIAS_TAKEN` | Someone already has it. Codes are unique across all of Snip, whatever the letter case |

**A short link shows a "gone" page (410).** It's in Trash. Restore it from **Trash** within 30 days.

**A short link shows "too many requests".** One visitor may open 300 short links a minute, and one link may be
opened 5,000 times a minute in all.

**No System health page.** It's only for the admins of the company that runs Snip. Set `OPS_COMPANY_DOMAIN` to
your company's domain and restart the API and the worker.

## Login with Snip and XYZ

**XYZ comes straight back with a setup error.** Its four settings in `xyz/.env.local` aren't all set:
`SNIP_ISSUER`, `SNIP_CLIENT_ID`, `SNIP_CLIENT_SECRET` and `XYZ_SESSION_SECRET`.

**XYZ says the issuer is wrong.** `SNIP_ISSUER` must be exactly what Snip calls itself: the web app's address plus
`/api`, so `http://localhost:3000/api` on your machine and in Docker. Snip's discovery document says it, at
http://localhost:3000/api/.well-known/openid-configuration.

**Snip refuses to send you back to the app.** The address must match one on the project exactly, port and path
included: `http://localhost:3002/login/snip`. Add it in Snip Cloud if it's missing.

**"You're not on … 's list in Snip Cloud".** Only the project's people may sign in to the app. Add the person on
the project's page.

**`invalid_client` from the token call.** The client ID or secret is wrong. A new secret stops the old one at
once, so copy the new one into the app.

**Everyone was signed out of the app.** If `keys/snip_signing_key.pem` was deleted, Snip made a new signing key,
and tokens signed with the old one no longer check out. Signing in again works.

## Tests

**The backend tests can't reach RabbitMQ.** They use their own vhost, `snip_test`. Make it and give your RabbitMQ
user rights on it:

```bash
rabbitmqctl add_vhost snip_test
rabbitmqctl set_permissions -p snip_test snip '.*' '.*' '.*'
```

**The tests can't make their database.** Each run makes a throwaway database and drops it at the end, so the
Postgres account in `MIGRATIONS_DATABASE_URL` (or `DATABASE_URL`) must be allowed to create databases.

**Tests fail at random.** Something else is using the vhost `snip_test`, most likely a load-lab drill or a worker
started for it. Wait for it to finish; never run the tests during a drill.

## Still stuck

- The API's terminal shows the error behind a 500, and `/health` shows what's down.
- [`../agent/known-limits.md`](../agent/known-limits.md) lists what Snip doesn't do yet, on purpose or for later.
