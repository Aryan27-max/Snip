# The database

Postgres holds everything that must last. It has 29 tables: 28 of Snip's own, plus `alembic_version`, which
records how far the migrations have got. This page shows how the tables hang together, with one line on each. Every
column, index and rule is in [`../agent/database.md`](../agent/database.md).

## Rules every table follows

- **Each company's rows are kept apart by Postgres itself.** Every table with company data has a `company_id`,
  and row-level security shows a request only its own company's rows. With no company set, every table looks
  empty.
- **Secrets are never stored as they are.** Passwords are kept as bcrypt hashes; session tokens, link tokens,
  codes and app secrets as SHA-256 or keyed hashes. Visitors' IPs are kept only as a keyed hash. A copy of the
  database can't sign anyone in.
- **Nothing is deleted to hide it.** A link in Trash has a `deleted_at` date, a disabled person a `disabled_at`,
  a used invite a `used_at`. The audit log can only grow.
- **Times are in UTC.**

## Two accounts

| Account | Used by | May |
|---|---|---|
| The owner (your own Postgres account) | Alembic (the migrations) and backups | Everything: it owns the tables |
| `snip_app` | The API and the worker | Read and write rows, only through row-level security. It can't switch that off, create databases or roles, or change or delete audit rows |

`GET /health` says `"row_level_security": "on (as snip_app)"` when the app connects the right way, and a loud `OFF`
when it doesn't.

## The core: companies, people, workspaces and links

In these diagrams `||--o{` reads "one to many": one company has many users.

```mermaid
erDiagram
    companies ||--o{ users : "employs"
    companies ||--o{ workspaces : "has"
    workspaces ||--o{ workspace_members : "has"
    users ||--o{ workspace_members : "belongs as"
    workspaces ||--o{ links : "holds"
    users ||--o{ links : "owns"
    links ||--o{ clicks : "gets"
    links ||--o{ link_events : "history"
    links ||--o{ link_shares : "shared as"
    users ||--o{ link_shares : "sees as Viewer"
    links ||--o{ link_alerts : "over the limit"
```

| Table | One line |
|---|---|
| `companies` | One row per company, made at sign-up from the work email's domain |
| `users` | One row per person. Each belongs to one company and has one company role |
| `workspaces` | A group of links for one team or campaign |
| `workspace_members` | Who is in a workspace, and their role there: coordinator, member or viewer |
| `links` | One row per short code. Codes are unique across all of Snip, whatever the letter case |
| `link_events` | A link's history: every change, who made it and when |
| `clicks` | One row per visit: when, where from, the device, the country and a hash of the IP. The biggest table |
| `link_shares` | One link shared with one Viewer until an end date |
| `link_alerts` | "This link went over its limit": shown to its workspace's coordinators |

## Signing in

```mermaid
erDiagram
    companies ||--o{ users : "employs"
    roles ||--o{ users : "gives a role to"
    users ||--o{ sessions : "signed in as"
    users ||--o{ login_otps : "is sent codes"
    users ||--o{ magic_links : "is sent links"
```

| Table | One line |
|---|---|
| `roles` | The four company roles: admin, coordinator, member and viewer |
| `sessions` | One row per signed-in browser. It holds a hash of the cookie's secret, never the secret |
| `login_otps` | The emailed 6-digit codes, as keyed hashes: one live code per person for each purpose |
| `magic_links` | Invite links and admins' reset links, as hashes. Kept after use, so the page can say "already used" |

## Login with Snip

```mermaid
erDiagram
    companies ||--o{ oauth_clients : "owns"
    oauth_clients ||--o{ oauth_redirect_uris : "sends back to"
    oauth_clients ||--o{ project_members : "allows"
    oauth_clients ||--o{ oauth_consents : "was allowed by"
    oauth_clients ||--o{ oauth_codes : "issues"
    users ||--o{ project_members : "is"
```

| Table | One line |
|---|---|
| `oauth_clients` | One Snip Cloud project: an outside app that uses Login with Snip. Its secret is kept only as a hash |
| `oauth_redirect_uris` | The exact addresses Snip may send people back to. A project always keeps at least one |
| `project_members` | Who may sign in to the app, tagged `admin` or `viewer` |
| `oauth_consents` | Who already pressed Allow, so they're asked only once |
| `oauth_codes` | The one-time codes an app swaps for an ID token: 60 seconds, once |

## Background work, notices and the audit log

```mermaid
erDiagram
    companies ||--o{ outbox : "events waiting"
    companies ||--o{ processed_events : "already handled"
    companies ||--o{ audit_log : "who did what"
    users ||--o{ notifications : "is told"
    users ||--o{ notification_prefs : "chooses"
    users |o--o{ email_log : "was emailed"
```

| Table | One line |
|---|---|
| `outbox` | Events waiting to go to RabbitMQ, saved in the same transaction as the change they tell about |
| `processed_events` | Which messages each of the worker's consumers has already handled, so the work is done once |
| `email_log` | Every email Snip tried to send, and how it went: sent, waiting for a retry, failed, or queued again by Retry |
| `notifications` | One in-app notice for one person: at most one per person per event |
| `notification_prefs` | A person's choice for one kind of notice: in the app, by email, or both |
| `audit_log` | Who did what, and when. Rows can be added and read, never changed or deleted |

`|o--o{` means the link may be empty: an email log row names a person only when the email was for one.

## Repeated requests and reports

```mermaid
erDiagram
    users ||--o{ idempotency_keys : "sent"
    users ||--o{ reports : "asked for"
    users ||--o{ report_schedules : "repeats"
    report_schedules |o--o{ reports : "made"
    workspaces |o--o{ reports : "covers"
```

| Table | One line |
|---|---|
| `idempotency_keys` | "This request was already done": the first answer, sent again for a repeated `Idempotency-Key` |
| `reports` | One report someone asked for, and where it is: queued, running, ready, failed, cancelled, or expired after 7 days |
| `report_schedules` | "Make this report every Monday at 08:00", in the person's time zone |

## Not company data

| Table | One line |
|---|---|
| `rate_limits` | Rate-limit counters, used only when they're kept in Postgres instead of Redis |
| `alembic_version` | Which migration the database is at. Only Alembic uses it |

## How the database changes

Only through migrations in `alembic/versions/`: 21 of them, from `0001` to `0021`. They're kept as they were
written, so you can see how the database grew ([`how-it-grew.md`](how-it-grew.md)). A change is always a new
migration, never an edit to an old one ([`../agent/migrations.md`](../agent/migrations.md)).

```bash
.venv/bin/alembic current        # which migration the database is at
.venv/bin/alembic upgrade head   # bring it up to date
```
