# The database

_Checked against commit `121692a` on 2026-12-23: every table, column, type, default, key, check, index, policy,
grant and function below was read from the live database at migration `0021`; the indexes were read again at
`0022` on 2026-12-24._

Snip keeps everything that matters in one Postgres 18 database. Redis, Kafka and RabbitMQ only carry things that can
be rebuilt or sent again ([`redis.md`](redis.md), [`messaging.md`](messaging.md)). Where the truth lives:

- **The live database and `alembic/versions/`** decide what exists. Change the schema only with a new migration
  ([`migrations.md`](migrations.md)).
- **`database/models.py`** describes the same tables for SQLAlchemy. Keep it in step with every migration.
- **`database/tenant.py`** tells Postgres who is asking (row-level security, below).

Development uses the database `DATABASE_URL` names; each test run makes its own `snip_test_<random>` and drops it; the
load lab uses `snip_load`; Docker uses `snip`. To write or check docs, read the catalog only, never data rows.

## Quick facts

| What | Number |
|---|---|
| Tables | 29: 28 of the app's, plus `alembic_version` |
| Migrations | 22 (`0001` … `0022`), all kept on purpose |
| Row-level security | on 26 tables, all forced; not on `roles`, `rate_limits`, `alembic_version` |
| Policies | 73, all permissive, all for the role `snip_app` |
| Functions | 15: 11 run with the owner's rights (`SECURITY DEFINER`), 4 with the caller's |
| Constraints | 29 primary keys, 26 unique, 63 foreign keys, 43 checks, 187 NOT NULL (Postgres 18 lists these as constraints too) |
| Indexes | 105: 55 behind keys, 50 others (3 of them unique) |
| Triggers | none: every rule is a constraint, a policy or app code |

## Two accounts

| Account | Setting | Used by | Can |
|---|---|---|---|
| The owner | `MIGRATIONS_DATABASE_URL` | Alembic, `pg_dump`, `python -m database.app_role`, the test set-up | everything: it owns all 29 tables. In development and Docker it is a superuser, so row-level security doesn't apply to it |
| `snip_app` | `DATABASE_URL` | the API and the worker | only what the grants below allow, always under row-level security |

`snip_app` is made by migration `0011` with no password. `python -m database.app_role` gives it one: it sends
Postgres only a SCRAM-SHA-256 hash, copies `.env` to `backups/`, rewrites `DATABASE_URL` and `MIGRATIONS_DATABASE_URL`,
and never prints the password. In Docker, the `migrate` container runs `docker/set_app_password.py` after
`alembic upgrade head`: the same hash-only way, with the password the `setup` container made.

What `snip_app` is, checked by `tests/org/test_row_level_security.py`:

- may sign in; not a superuser; can't bypass row-level security; can't create databases or roles;
- can't create anything in the schema `public`, can't `ALTER` a table (so it can't turn row-level security off),
  can't read `alembic_version`, can't become another role, and may read `roles` but never change it;
- may use the 17 sequences behind the `serial` ids, and run the 11 definer functions (nobody else may:
  `EXECUTE` is taken away from everyone else).

## Row-level security: each request sees one company

Every table with company data has `company_id` and policies like `company_id = snip_company()`. The three settings
behind them are set by `database/tenant.py`:

| Setting | Read by | Means |
|---|---|---|
| `snip.company_id` | `snip_company()` | whose rows are visible at all |
| `snip.user_id` | `snip_user()` | whose personal rows (sessions, codes, keys, notices) are "yours" |
| `snip.role` | `snip_role()` | `admin`, `coordinator`, `member`, `viewer`, or `system` |

How it works:

1. The settings are made with `set_config(name, value, true)`: they last one transaction and vanish at `COMMIT`, so
   a pooled connection never carries them to the next request. An `after_begin` hook puts the request's context back
   at the start of each new transaction.
2. With nothing set, every policy is false: a query that forgot to say who is asking sees **no rows** and can write
   none. `tests/org/test_row_level_security.py` runs plain SQL as `snip_app` to prove it, table by table.
3. `use_person(db, user)` acts as a signed-in person. `use_context(db, company, user, role)` sets the three values
   directly; `apply_context(connection, …)` does the same on a plain connection (the redirect and the click writer,
   which skip the ORM).
4. Before sign-in the company isn't known. `snip_find(kind, value)` answers "whose is this email / Google id /
   session hash / link hash / OAuth code hash / client id / domain / company name?" with two ids, never rows.
   `person_by()`, `find_owner()` and `use_company_of()` in `tenant.py` wrap it.
5. **`system`** is the app acting for nobody in particular, but still inside one company: sign-up (no active admin
   yet), the clean-up job, the worker's consumers and scheduler, and `/oauth/token`. Jobs visit companies one at a
   time (`company_ids()`).
6. Every row-level-security table is `FORCE`d: the policies apply to the table owner too. Only a superuser skips them.
7. `company_id` defaults to `snip_company()`, so a new row lands in the current company by itself. The foreign keys
   that tie a row to its parent are pairs, like `(user_id, company_id)` → `users (id, company_id)`: such a row can't
   point into another company. There are 23, named `*_same_company`. Pointers to who did something (`invited_by`,
   `deleted_by` …) are single, and so are the user pointers of `email_log`, `idempotency_keys`, `notifications`,
   `notification_prefs` and `audit_log`: there, the policies and the code keep the row in its company.
8. The definer functions are the only ways around the policies. Each answers with ids, a yes/no or a count, never
   rows, and each sets `search_path = public, pg_temp`, so nothing can be slipped in ahead of the real tables.

## How the tables hang together

Every table but `roles`, `rate_limits` and `alembic_version` also points at `companies`; those lines are left out
below unless the company is the table's main parent. `||--o{` reads "one to many"; `|o--o{` means the pointer may be
empty.

People and sign-in:

```mermaid
erDiagram
    companies ||--o{ users : "employs"
    roles ||--o{ users : "gives a role to"
    users ||--o{ sessions : "signed in as"
    users ||--o{ login_otps : "is sent codes"
    users ||--o{ magic_links : "is sent links"
```

Workspaces and links:

```mermaid
erDiagram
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

Login with Snip (Snip Cloud projects):

```mermaid
erDiagram
    companies ||--o{ oauth_clients : "owns"
    oauth_clients ||--o{ oauth_redirect_uris : "sends back to"
    oauth_clients ||--o{ project_members : "allows"
    oauth_clients ||--o{ oauth_consents : "was allowed by"
    oauth_clients ||--o{ oauth_codes : "issues"
    users ||--o{ project_members : "is"
    users ||--o{ oauth_consents : "gave"
    users ||--o{ oauth_codes : "signed in with"
```

Messaging, the audit log and notifications:

```mermaid
erDiagram
    companies ||--o{ outbox : "events waiting"
    companies ||--o{ processed_events : "already handled"
    companies ||--o{ audit_log : "who did what"
    users |o--o{ audit_log : "did"
    users |o--o{ email_log : "was emailed"
    users ||--o{ notifications : "is told"
    users ||--o{ notification_prefs : "chooses"
```

Repeated requests and reports:

```mermaid
erDiagram
    users ||--o{ idempotency_keys : "sent"
    users ||--o{ reports : "asked for"
    users ||--o{ report_schedules : "repeats"
    report_schedules |o--o{ reports : "made"
    workspaces |o--o{ reports : "covers"
    workspaces |o--o{ report_schedules : "covers"
```

## Conventions every table follows

- **Times** are `timestamptz`, written in UTC. Days a person picks (a report's range) are `date` plus a `time_zone`.
- **Ids** are `serial` integers (`bigint` for the big tables). The six tables made from `0018` on use identity columns.
- **Secrets are never stored as they are.** Passwords: bcrypt. Session tokens, link tokens, OAuth codes and client
  secrets: SHA-256. Login codes: HMAC-SHA256 with `JWT_SECRET`. Visitor IPs: HMAC-SHA256, cut to 32 characters.
- **Event ids** are ULIDs, checked with `^[0-9A-HJKMNP-TV-Z]{26}$` (26 Crockford base-32 characters).
- **Fixed lists are checks, not enum types**: `status IN (…)`. Adding a value means a migration that drops and
  re-adds the check.
- **Constraint names say what they guard**: `*_same_company` (a pair foreign key), `*_known` (a fixed list), `*_once`
  (one row per something), `*_is_ulid`, `*_is_sha256`, `*_shape`.
- **Every foreign key has an index that starts with its column**, so deleting or checking a parent row never
  reads a whole child table. Nullable "who did it" columns get a partial index `WHERE col IS NOT NULL`. The one
  exception is `users.role_id` (4 roles, never deleted). Added in `0022`; a new foreign key brings its index.
- **Nothing is deleted to hide it.** Trash is `deleted_at`; disabling is `disabled_at`; a used link keeps its row
  with `used_at`. The audit log is never changed or deleted.

## Tables

### Companies and people

#### `companies`

One row per company (tenant). Made at sign-up; every other table's `company_id` points here. _Migrations: 0001;
row-level security from 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. `snip_company()` returns this. |
| `tenant_id` | uuid |  |  | The company's public id: a random UUID made by the app. |
| `name` | varchar(120) |  |  | The company's name. Sign-up also refuses a name that differs only in case (`snip_find('company_name', …)`). |
| `domain` | varchar(120) |  |  | The email domain, e.g. `example.com`. Everyone's email must end in it (the app checks: a CHECK can't read another table). |
| `created_at` | timestamptz |  | `now()` | When the company signed up. |

- **Keys:** primary key `(id)`; unique `(domain)`; unique `(name)`; unique `(tenant_id)`.
- **Row-level security:**
  - read (`companies_read`): only your own company
  - change (`companies_change`): an admin or `system`; the row stays your company
  - add (`companies_add`): only `system` (sign-up), and only the company in the context
  - delete (`companies_remove`): only `system` (an abandoned sign-up is removed)
- **`snip_app` may:** read, add, change and delete.
- **Code:** `routes/auth/signup.py`, `routes/org/companies.py`.

#### `roles`

The four company roles. Ids never change: 1 `admin`, 2 `coordinator`, 3 `member`, 4 `viewer` (0006 renamed `maintainer`
and `user`, keeping the ids). No row-level security: it holds no company data. _Migrations: 0001; renamed in 0006._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | 1 to 4, as above. `users.role_id` points here. |
| `name` | varchar(20) |  |  | `admin`, `coordinator`, `member` or `viewer`. |

- **Keys:** primary key `(id)`; unique `(name)`.
- **Row-level security:** none.
- **`snip_app` may:** read; never change or delete.
- **Code:** `middleware/permissions.py` holds what each role may do; this table only names them.

#### `users`

One row per person. A person belongs to exactly one company and has one company role. _Migrations: 0001; `google_sub`
0002; one work `email` 0007; disabling and `last_sign_in_at` 0009; row-level security 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. `snip_user()` returns this. |
| `company_id` | integer |  |  | Their company. No default: sign-up and invites set it. |
| `role_id` | integer |  |  | Their company role (`roles`). |
| `full_name` | varchar(100) |  |  | Shown in the app and in emails. |
| `password_hash` | varchar(255) | yes |  | bcrypt hash. Empty until they set a password (sign-up, or accepting an invite). |
| `is_active` | boolean |  | `false` | True once they confirmed their sign-up code or accepted their invite. |
| `invited_by` | integer | yes |  | The admin who invited them. |
| `created_at` | timestamptz |  | `now()` | When the row was made (sign-up or invite). |
| `activated_at` | timestamptz | yes |  | When they became active. |
| `google_sub` | varchar(255) | yes |  | Google's permanent id for them, saved at their first Google sign-in. One Google account, one person. |
| `email` | varchar(254) |  |  | Their work email: the sign-in name and where codes and links go. Lowercase, on the company's domain. |
| `disabled_at` | timestamptz | yes |  | Set by Disable, cleared by Enable. A disabled person can't be active (check below). |
| `disabled_by` | integer | yes |  | The admin who disabled them. |
| `disabled_reason` | varchar(200) | yes |  | The admin's reason, shown on the Users page. |
| `last_sign_in_at` | timestamptz | yes |  | Set each time a session starts. |

- **Keys:** primary key `(id)`; unique `(email)`; unique `(google_sub)`; unique `(id, company_id)`.
- **Foreign keys:**
  - `company_id` → `companies`, delete refused
  - `disabled_by` → `users`, set null
  - `invited_by` → `users`, set null
  - `role_id` → `roles`, delete refused
- **Checks:**
  - `users_disabled_cant_sign_in`: `(disabled_at IS NULL) OR (NOT is_active)`
  - `users_email_lowercase`: `email = lower(email)`
- **Other indexes:**
  - `users_company_id_idx` `(company_id)`
  - `users_disabled_by_fk_idx` `(disabled_by)` where `disabled_by IS NOT NULL`
  - `users_invited_by_fk_idx` `(invited_by)` where `invited_by IS NOT NULL`
- **Row-level security:**
  - read (`users_read`): everyone in your company
  - add (`users_add`): an admin or `system`
  - change (`users_change`): yourself, or an admin or `system`; the row stays in your company
  - delete (`users_remove`): an admin or `system`
- **`snip_app` may:** read, add, change and delete.
- **Code:** `routes/org/users.py`, `routes/org/invites.py`, `services/org/users.py`, `middleware/auth.py`.

#### `sessions`

One row per signed-in browser. The cookie `snip_session` holds a secret; only its SHA-256 is stored. _Migrations: 0008;
`invite` added to `signed_in_with` in 0009; `company_id` 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | serial | Internal id. |
| `user_id` | integer |  |  | Who is signed in. |
| `token_hash` | varchar(64) |  |  | SHA-256 (64 hex characters) of the cookie's secret. Never the secret itself. |
| `signed_in_with` | varchar(20) |  |  | How they proved who they are (check below). |
| `user_agent` | varchar(200) | yes |  | The browser, shown on the account page. |
| `created_at` | timestamptz |  | `now()` | Sign-in time. |
| `last_seen_at` | timestamptz |  | `now()` | Moved forward at most once a minute while the session is used. Idle longer than `SESSION_IDLE_MINUTES` (30) ends it. |
| `expires_at` | timestamptz |  |  | Sign-in time plus `SESSION_HOURS` (12): the hard end. |
| `company_id` | integer |  | `snip_company()` | Their company (filled in from the context). |

- **Keys:** primary key `(id)`; unique `(token_hash)`.
- **Foreign keys:**
  - `user_id` → `users`, cascade
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
- **Checks:**
  - `sessions_signed_in_with_known`:
    `signed_in_with IN ('password', 'code', 'password+code', 'google', 'google+code', 'signup', 'invite')`
  - `sessions_token_hash_is_sha256`: `token_hash ~ '^[0-9a-f]{64}$'`
- **Other indexes:** `ix_sessions_user_id` `(user_id)`.
- **Row-level security:** everything (`sessions_own`, every command): your own sessions; an admin or `system` any in the
  company.
- **`snip_app` may:** read, add, change and delete.
- **Code:** `services/auth/sessions.py`; the clean-up job deletes ended ones.

#### `login_otps`

Emailed 6-digit codes. One live code per person per purpose. _Migrations: 0001; `purpose` 0008; `company_id` 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `user_id` | integer |  |  | Whose code it is. |
| `code_hash` | varchar(64) |  |  | HMAC-SHA256 of the code, keyed with `JWT_SECRET`. Never the digits. |
| `attempts` | integer |  | `0` | Wrong tries so far. At `OTP_MAX_ATTEMPTS` (5) the code is locked (429 `CODE_LOCKED`). |
| `created_at` | timestamptz |  |  | When it was sent (set by the app). |
| `expires_at` | timestamptz |  |  | Sent time plus `OTP_MINUTES` (10). |
| `purpose` | varchar(20) |  |  | What the code is for (check below). A code made for one purpose never works for another. |
| `company_id` | integer |  | `snip_company()` | Their company. |

- **Keys:** primary key `(id)`; unique `(user_id, purpose)`.
- **Foreign keys:**
  - `user_id` → `users`, cascade
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
- **Checks:** `login_otps_purpose_known`: `purpose IN ('signup', 'signin', 'second_step', 'google_step', 'reset')`.
- **Row-level security:** everything (`login_otps_own`, every command): your own codes; an admin or `system` any in the
  company.
- **`snip_app` may:** read, add, change and delete.
- **Code:** `services/auth/otp.py`; the clean-up job deletes expired codes.

#### `magic_links`

Invite links and admin reset links. One per person per purpose: a new one replaces the old (an old token then answers
400 `INVITE_LINK_INVALID` or `RESET_LINK_INVALID`). _Migrations: 0001; kept after use, with `used_at`, `revoked_at`,
`sent_by`, `note` and resend counts, in 0009; `company_id` 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `user_id` | integer |  |  | Who the link is for. |
| `purpose` | varchar(10) |  |  | `invite` or `reset`. |
| `token_hash` | varchar(64) |  |  | SHA-256 of the link's token. Never the token. |
| `created_at` | timestamptz |  |  | When it was sent. |
| `expires_at` | timestamptz |  |  | Invites: `INVITE_LINK_HOURS` (48). Resets: `RESET_LINK_MINUTES` (30). |
| `used_at` | timestamptz | yes |  | Set when the link is used. The row stays, so the page can say why a link no longer works. |
| `revoked_at` | timestamptz | yes |  | Set when the admin presses Revoke. |
| `sent_by` | integer | yes |  | The admin who sent it. |
| `note` | varchar(300) | yes |  | The admin's own note in the invite email. |
| `resends` | integer |  | `0` | Times Resend was pressed in the current 24 hours (at most 5). |
| `resends_since` | timestamptz | yes |  | Start of those 24 hours. |
| `company_id` | integer |  | `snip_company()` | Their company. |

- **Keys:** primary key `(id)`; unique `(token_hash)`; unique `(user_id, purpose)`.
- **Foreign keys:**
  - `sent_by` → `users`, set null
  - `user_id` → `users`, cascade
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
- **Checks:**
  - `magic_links_purpose_check`: `purpose IN ('invite', 'reset')`
  - `magic_links_resends_in_range`: `(resends >= 0) AND (resends <= 5)`
- **Other indexes:**
  - `magic_links_sent_by_fk_idx` `(sent_by)` where `sent_by IS NOT NULL`
- **Row-level security:** everything (`magic_links_own`, every command): your own links; an admin or `system` any in the
  company.
- **`snip_app` may:** read, add, change and delete.
- **Code:** `services/auth/magic_link.py`, `routes/org/users.py`; the clean-up job deletes expired reset links (expired
  invites stay, so the Users page can show them).

### Workspaces and links

#### `workspaces`

A group of links for one team or campaign. Each person in it has a workspace role (`workspace_members`). _Migrations:
0012._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `name` | varchar(60) |  |  | 1–60 characters after trimming. Unique in the company among live workspaces, ignoring case. |
| `description` | varchar(300) | yes |  | Optional. |
| `created_by` | integer | yes |  | The coordinator who made it (its first coordinator). |
| `created_at` | timestamptz |  | `now()` | When it was made. |
| `archived_at` | timestamptz | yes |  | Set = archived: no new links, edits or shares there until it's restored. |
| `archived_by` | integer | yes |  | Who archived it. |

- **Keys:** primary key `(id)`; unique `(id, company_id)`.
- **Foreign keys:**
  - `archived_by` → `users`, set null
  - `company_id` → `companies`, cascade
  - `created_by` → `users`, set null
- **Checks:** `workspaces_name_length`: `(length(btrim(name)) >= 1) AND (length(btrim(name)) <= 60)`.
- **Other indexes:**
  - `workspaces_archived_by_fk_idx` `(archived_by)` where `archived_by IS NOT NULL`
  - `workspaces_created_by_fk_idx` `(created_by)` where `created_by IS NOT NULL`
  - `workspaces_live_name_key` unique `(company_id, lower(name))` where `archived_at IS NULL`
- **Row-level security:**
  - read (`workspaces_read`): company coordinators and `system` see every one; anyone else only workspaces they're in
  - add (`workspaces_add`): a company coordinator, as `created_by`
  - change (`workspaces_change`): `system`, or a coordinator of that workspace
  - delete (`workspaces_remove`): only `system`
- **`snip_app` may:** read, add, change and delete.
- **Code:** `routes/org/workspaces.py`.

#### `workspace_members`

Who is in a workspace, and their role there. A workspace role is never above the person's company role
(`snip_role_rank`). Admins are never in workspaces. _Migrations: 0012._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `workspace_id` | integer |  |  | The workspace. |
| `user_id` | integer |  |  | The person. |
| `company_id` | integer |  | `snip_company()` | Their company. |
| `role` | varchar(20) |  |  | `coordinator`, `member` or `viewer` in this workspace. |
| `added_by` | integer | yes |  | Who added them. |
| `added_at` | timestamptz |  | `now()` | When. |

- **Keys:** primary key `(workspace_id, user_id)`.
- **Foreign keys:**
  - `added_by` → `users`, set null
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
  - `(workspace_id, company_id)` → `workspaces (id, company_id)`, cascade
- **Checks:** `workspace_members_role_known`: `role IN ('coordinator', 'member', 'viewer')`.
- **Other indexes:**
  - `workspace_members_added_by_fk_idx` `(added_by)` where `added_by IS NOT NULL`
  - `workspace_members_user_idx` `(user_id)`
- **Row-level security:**
  - read (`workspace_members_read`): admins, coordinators and `system` see every row; anyone else only the rows of
    workspaces they're in
  - add (`workspace_members_add`): the role can't be above the person's company role, and the one adding is `system`, a
    coordinator of that workspace, or a coordinator adding themselves as coordinator to a workspace with none left
    (take-over)
  - change (`workspace_members_change`): an admin, `system`, or a coordinator of that workspace; the new role still
    can't be above the person's company role
  - delete (`workspace_members_remove`): `system`, or a coordinator of that workspace
- **`snip_app` may:** read, add, change and delete.
- **Code:** `routes/org/workspaces.py`; `routes/org/users.py` (a company role change also lowers workspace roles).

#### `links`

One row per short code. Codes are global: one code means one link on the whole platform (FR-T5). Trash is `deleted_at`
being set. _Migrations: 0013; `links_read` widened to shared links in 0015._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `workspace_id` | integer |  |  | Its workspace. Never changes. |
| `owner_id` | integer |  |  | The person who owns it. Changed only by Change owner. |
| `code` | varchar(40) |  |  | The short code. Letters, digits and inner `-`, at most 40. Unique on the platform, even ignoring case. Never changes. |
| `destination` | varchar(2048) |  |  | Where it redirects. Must start with `http://` or `https://`. The very next redirect uses a new one. |
| `title` | varchar(200) | yes |  | Optional label. |
| `tags` | varchar(30)[] |  | `'{}'` | Up to 10 tags of up to 30 characters. |
| `created_at` | timestamptz |  | `now()` | When it was made. |
| `updated_at` | timestamptz | yes |  | Last edit. |
| `updated_by` | integer | yes |  | Who made the last edit. |
| `deleted_at` | timestamptz | yes |  | Set = in Trash: it stops redirecting at once (410). Erased `TRASH_DAYS` (30) later. |
| `deleted_by` | integer | yes |  | Who put it in Trash. |

- **Keys:** primary key `(id)`; unique `(id, company_id)`.
- **Foreign keys:**
  - `deleted_by` → `users`, set null
  - `(owner_id, company_id)` → `users (id, company_id)`, cascade
  - `updated_by` → `users`, set null
  - `(workspace_id, company_id)` → `workspaces (id, company_id)`, cascade
- **Checks:**
  - `links_code_shape`: `code ~ '^[A-Za-z0-9]([A-Za-z0-9-]{0,38}[A-Za-z0-9])?$'`
  - `links_destination_http`: `destination ~* '^https?://'`
  - `links_tags_max`: `cardinality(tags) <= 10`
- **Other indexes:**
  - `links_code_lower_key` unique `(lower(code))`
  - `links_deleted_by_fk_idx` `(deleted_by)` where `deleted_by IS NOT NULL`
  - `links_owner_idx` `(owner_id)`
  - `links_tags_idx` GIN `(tags)`
  - `links_trash_idx` `(deleted_at)` where `deleted_at IS NOT NULL`
  - `links_updated_by_fk_idx` `(updated_by)` where `updated_by IS NOT NULL`
  - `links_workspace_idx` `(workspace_id, created_at)`
- **Row-level security:**
  - read (`links_read`): company coordinators and `system`; anyone in its workspace; anyone it's shared with (unexpired,
    and still active: `snip_shared_with_me`). In Trash, only `system`, its owner and the workspace's coordinators still
    see it
  - add (`links_add`): as its owner, a coordinator or member of a live workspace; a code of 3 characters or fewer only
    for a company coordinator who coordinates that workspace (FR-L2)
  - change (`links_change`): a coordinator of its workspace (any link), or its owner while a member there; the workspace
    must be live
  - delete (`links_erase`): only `system` (the erase after Trash): nobody erases a link early
- **`snip_app` may:** read, add and delete; change only `deleted_at`, `deleted_by`, `destination`, `owner_id`, `tags`,
  `title`, `updated_at`, `updated_by`.
- **Code:** `routes/links/links.py`; the redirect reads it through `snip_link_by_code()`.

#### `link_events`

A link's history: one row per change ("every change is logged"). _Migrations: 0013; `shared` and `unshared` actions
0015._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | serial | Internal id. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `link_id` | integer |  |  | The link. |
| `user_id` | integer | yes |  | Who did it. |
| `action` | varchar(30) |  |  | What happened (check below). |
| `detail` | jsonb |  | `'{}'` | What changed, e.g. the old and new destination. |
| `at` | timestamptz |  | `now()` | When. |

- **Keys:** primary key `(id)`.
- **Foreign keys:**
  - `(link_id, company_id)` → `links (id, company_id)`, cascade
  - `user_id` → `users`, set null
- **Checks:** `link_events_action_known`:
  `action IN ('created', 'edited', 'owner_changed', 'trashed', 'restored', 'shared', 'unshared')`.
- **Other indexes:**
  - `link_events_link_idx` `(link_id, at)`
  - `link_events_user_id_fk_idx` `(user_id)` where `user_id IS NOT NULL`
- **Row-level security:**
  - read (`link_events_read`): `system`, the link's owner, or a coordinator of its workspace
  - add (`link_events_add`): as yourself, for a link you can see
- **`snip_app` may:** read and add; never change or delete.
- **Code:** `routes/links/links.py` (`record()` writes the row and the link's event together).

#### `clicks`

One row per visit to a short link (GET only; HEAD isn't saved). The biggest table. _Migrations: 0014; `event_id`
replaced `queue_id` in 0017._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | serial | Internal id. |
| `company_id` | integer |  | `snip_company()` | The link's company. |
| `link_id` | integer |  |  | The link. |
| `at` | timestamptz |  | `now()` | When the visit happened. |
| `referrer` | varchar(100) |  | `'direct'` | Where the visitor came from: a known site's name (`instagram`, `google` …), the bare host of any other site, or `direct`. |
| `device` | varchar(20) |  | `'Other'` | From the User-Agent (check below). |
| `country` | varchar(2) | yes |  | Two capital letters, only from our own proxy's `COUNTRY_HEADER`. |
| `ip_hash` | varchar(32) |  |  | HMAC-SHA256 of the visitor's IP with `JWT_SECRET`, cut to 32 hex characters. Counts unique visitors; can't be turned back into the IP. |
| `is_bot` | boolean |  | `false` | A link-preview bot (WhatsApp, Slack …): saved, never counted. |
| `event_id` | varchar(26) | yes |  | The click's ULID, made once by the redirect and carried in its Kafka message: a click read twice is saved once. Empty for clicks saved straight to Postgres (`REDIRECT_MODE=postgres`). |

- **Keys:** primary key `(id)`.
- **Foreign keys:** `(link_id, company_id)` → `links (id, company_id)`, cascade.
- **Checks:**
  - `clicks_country_shape`: `country ~ '^[A-Z]{2}$'`
  - `clicks_device_known`: `device IN ('iOS', 'Android', 'Windows', 'macOS', 'Linux', 'Other')`
  - `clicks_event_id_is_ulid`: `event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'`
  - `clicks_ip_hash_shape`: `ip_hash ~ '^[0-9a-f]{32}$'`
- **Other indexes:**
  - `clicks_event_key` unique `(event_id)` where `event_id IS NOT NULL`
  - `clicks_link_idx` `(link_id, at)`
- **Row-level security:**
  - read (`clicks_read`): `system`, or anyone who can see the link (the links table's rules decide)
  - add (`clicks_add`): only `system` (the redirect and the click writer)
- **`snip_app` may:** read and add; never change or delete.
- **Code:** `services/links/clicks.py` (writes), `services/links/stats.py` (reads).

#### `link_shares`

One link shared with one Viewer until an end date ("Option B"). Sharing again moves the end date (one row per link and
person). An expired share stops working by itself: the read rule compares `expires_at` with `now()`. _Migrations: 0015._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `link_id` | integer |  |  | The link. |
| `user_id` | integer |  |  | The Viewer it's shared with. |
| `shared_by` | integer | yes |  | Who shared it. |
| `created_at` | timestamptz |  | `now()` | When it was (last) shared. |
| `expires_at` | timestamptz |  |  | When it stops working. Always after `created_at`. |

- **Keys:** primary key `(id)`; unique `(link_id, user_id)`.
- **Foreign keys:**
  - `(link_id, company_id)` → `links (id, company_id)`, cascade
  - `shared_by` → `users`, set null
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
- **Checks:** `link_shares_ends_later`: `expires_at > created_at`.
- **Other indexes:**
  - `link_shares_shared_by_fk_idx` `(shared_by)` where `shared_by IS NOT NULL`
  - `link_shares_user_idx` `(user_id, expires_at)`
- **Row-level security:**
  - read (`link_shares_read`): `system`; the Viewer (their own row); a coordinator of the link's workspace; the link's
    owner while a member there
  - add (`link_shares_add`): as `shared_by`; the link is live (not in Trash) in a live workspace; you coordinate that
    workspace, or own the link as a member; the person is an active, enabled Viewer
  - change (`link_shares_change`): the same as add, before and after (sharing again)
  - delete (`link_shares_remove`): `system`, a coordinator of the workspace, or the link's owner while a member (allowed
    in Trash and archived workspaces too: taking access away always works)
- **`snip_app` may:** read, add and delete; change only `created_at`, `expires_at`, `shared_by`.
- **Code:** `routes/links/link_sharing.py`.

#### `link_alerts`

"This code went over its limit": written the first time a minute's redirects of one code pass `REDIRECT_CODE` (5,000 a
minute). The workspace's coordinators see it. _Migrations: 0015._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | serial | Internal id. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `link_id` | integer |  |  | The link. |
| `kind` | varchar(20) |  | `'code_limit'` | Always `code_limit`. |
| `window_start` | timestamptz |  |  | The minute it went over. One alert per link per minute. |
| `created_at` | timestamptz |  | `now()` | When it was written. |

- **Keys:** primary key `(id)`; unique `(link_id, kind, window_start)`.
- **Foreign keys:** `(link_id, company_id)` → `links (id, company_id)`, cascade.
- **Checks:** `link_alerts_kind_known`: `kind = 'code_limit'`.
- **Other indexes:** `link_alerts_recent_idx` `(company_id, created_at)`.
- **Row-level security:**
  - read (`link_alerts_read`): `system`, or a coordinator of the link's workspace
  - add (`link_alerts_add`): only `system` (the redirect)
- **`snip_app` may:** read and add; never change or delete.
- **Code:** `services/links/alerts.py`; read by `GET /links/alerts`.

### Login with Snip (Snip Cloud projects)

#### `oauth_clients`

One Snip Cloud project: an outside app that uses Login with Snip. _Migrations: 0003; row-level security 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `company_id` | integer |  |  | The company that owns the project. No default: set when it's made. |
| `created_by` | integer | yes |  | Who made it. |
| `name` | varchar(100) |  |  | Shown on the consent screen. |
| `client_id` | varchar(64) |  |  | The project's public id, sent by the outside app. |
| `client_secret_hash` | varchar(64) |  |  | SHA-256 of the secret. The secret is shown once, when made or replaced. |
| `created_at` | timestamptz |  | `now()` | When it was made. |

- **Keys:** primary key `(id)`; unique `(client_id)`; unique `(id, company_id)`.
- **Foreign keys:**
  - `company_id` → `companies`, delete refused
  - `created_by` → `users`, set null
- **Other indexes:**
  - `oauth_clients_company_id_fk_idx` `(company_id)`
  - `oauth_clients_created_by_fk_idx` `(created_by)` where `created_by IS NOT NULL`
- **Row-level security:**
  - read (`oauth_clients_read`): everyone in the company
  - everything (`oauth_clients_manage`, every command): an admin, a coordinator or `system`
- **`snip_app` may:** read, add, change and delete.
- **Code:** `routes/org/cloud.py`, `services/org/cloud_projects.py`; `/oauth/token` finds it with
  `snip_find('client', …)`.

#### `oauth_redirect_uris`

The exact addresses Snip may send the browser back to after Login with Snip. A project keeps at least one. _Migrations:
0003; `company_id` 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `oauth_client_id` | integer |  |  | The project. |
| `uri` | varchar(500) |  |  | Matched exactly, character for character. Unique per project. |
| `company_id` | integer |  | `snip_company()` | The project's company. |

- **Keys:** primary key `(id)`; unique `(oauth_client_id, uri)`.
- **Foreign keys:**
  - `oauth_client_id` → `oauth_clients`, cascade
  - `(oauth_client_id, company_id)` → `oauth_clients (id, company_id)`, cascade
- **Row-level security:**
  - read (`oauth_redirect_uris_read`): everyone in the company
  - everything (`oauth_redirect_uris_manage`, every command): an admin, a coordinator or `system`
- **`snip_app` may:** read, add, change and delete.
- **Code:** `routes/org/cloud.py`, `services/auth/oauth_authorize.py`.

#### `project_members`

The allowlist: who may sign in to the outside app, and as what. _Migrations: 0003; `company_id` 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `oauth_client_id` | integer |  |  | The project. |
| `user_id` | integer |  |  | The person (same company). |
| `role` | varchar(10) |  |  | `admin` or `viewer`: the `role` claim in the ID token. Not a company role. |
| `created_at` | timestamptz |  | `now()` | When they were added. |
| `company_id` | integer |  | `snip_company()` | The project's company. |

- **Keys:** primary key `(id)`; unique `(oauth_client_id, user_id)`.
- **Foreign keys:**
  - `oauth_client_id` → `oauth_clients`, cascade
  - `(oauth_client_id, company_id)` → `oauth_clients (id, company_id)`, cascade
  - `user_id` → `users`, cascade
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
- **Checks:** `project_members_role_check`: `role IN ('admin', 'viewer')`.
- **Other indexes:**
  - `project_members_user_id_fk_idx` `(user_id)`
- **Row-level security:**
  - read (`project_members_read`): everyone in the company
  - everything (`project_members_manage`, every command): an admin, a coordinator or `system`
- **`snip_app` may:** read, add, change and delete.
- **Code:** `routes/org/cloud.py`, `services/auth/oauth_authorize.py`.

#### `oauth_consents`

Who already pressed Allow for a project, so the consent screen shows once. _Migrations: 0004; `company_id` 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `oauth_client_id` | integer |  |  | The project. |
| `user_id` | integer |  |  | The person. |
| `created_at` | timestamptz |  | `now()` | When they pressed Allow. |
| `company_id` | integer |  | `snip_company()` | Their company. |

- **Keys:** primary key `(id)`; unique `(oauth_client_id, user_id)`.
- **Foreign keys:**
  - `oauth_client_id` → `oauth_clients`, cascade
  - `(oauth_client_id, company_id)` → `oauth_clients (id, company_id)`, cascade
  - `user_id` → `users`, cascade
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
- **Other indexes:**
  - `oauth_consents_user_id_fk_idx` `(user_id)`
- **Row-level security:** everything (`oauth_consents_own`, every command): your own rows; an admin or `system` any in
  the company.
- **`snip_app` may:** read, add, change and delete.
- **Code:** `services/auth/oauth_authorize.py`.

#### `oauth_codes`

Login with Snip's one-time codes: made by `POST /oauth/authorize`, swapped once at `POST /oauth/token`. _Migrations:
0003; `scope` 0005; `company_id` 0011._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | integer |  | serial | Internal id. |
| `oauth_client_id` | integer |  |  | The project. |
| `user_id` | integer |  |  | Who signed in. |
| `code_hash` | varchar(64) |  |  | SHA-256 of the code. Never the code. |
| `redirect_uri` | varchar(500) |  |  | Must be sent again, the same, when the code is swapped. |
| `code_challenge` | varchar(128) |  |  | PKCE: the S256 challenge the code's verifier must match. |
| `nonce` | varchar(255) |  |  | Copied into the ID token. |
| `created_at` | timestamptz |  |  | When it was made. |
| `expires_at` | timestamptz |  |  | Made time plus `OAUTH_CODE_SECONDS` (60). |
| `scope` | varchar(100) |  | `'openid'` | What was granted, e.g. `openid email profile`: the ID token carries only those claims. |
| `company_id` | integer |  | `snip_company()` | The person's company. |

- **Keys:** primary key `(id)`; unique `(code_hash)`.
- **Foreign keys:**
  - `oauth_client_id` → `oauth_clients`, cascade
  - `(oauth_client_id, company_id)` → `oauth_clients (id, company_id)`, cascade
  - `user_id` → `users`, cascade
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
- **Other indexes:**
  - `oauth_codes_oauth_client_id_fk_idx` `(oauth_client_id)`
  - `oauth_codes_user_id_fk_idx` `(user_id)`
- **Row-level security:** everything (`oauth_codes_own`, every command): your own codes; an admin or `system` any in the
  company.
- **`snip_app` may:** read, add, change and delete.
- **Code:** `services/auth/oauth_authorize.py`, `services/auth/oauth_token.py`; the clean-up job deletes expired codes.

### Messaging and background work

#### `outbox`

Events waiting to be sent to RabbitMQ. A request adds its event here in the same transaction as the change it tells
about; the worker's relay publishes it and marks it. A crash between commit and publish loses nothing (FR-MQ6). See
[`messaging.md`](messaging.md). _Migrations: 0020._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | identity | The order rows were added. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `event_id` | varchar(26) |  |  | The event's ULID. A row sent twice has the same id, and every consumer does it once. |
| `type` | varchar(100) |  |  | The event type, e.g. `link.shared`, `user.invited`, `trash.erase`. |
| `payload` | jsonb |  | `'{}'` | The event's payload. Never a code or a link: those travel only inside `email.send`, sealed. |
| `exchange` | varchar(20) |  |  | `snip.events`, or `snip.delay` for a message that waits. |
| `routing_key` | varchar(100) |  |  | The type, or `trash.erase` / `later.1d` … on `snip.delay`. |
| `delay_ms` | bigint | yes |  | How long a `trash.erase` message waits in RabbitMQ (at most 10 years: RabbitMQ refuses more). |
| `created_at` | timestamptz |  |  | The event's `occurred_at` (set by the app). |
| `published_at` | timestamptz | yes |  | When the relay sent it. Empty = still waiting. |

- **Keys:** primary key `(id)`; unique `(event_id)`.
- **Foreign keys:** `company_id` → `companies`, cascade.
- **Checks:**
  - `outbox_delay_fits`: `(delay_ms IS NULL) OR ((delay_ms >= 0) AND (delay_ms <= 315360000000))`
  - `outbox_event_id_is_ulid`: `event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'`
  - `outbox_exchange_known`: `exchange IN ('snip.events', 'snip.delay')`
- **Other indexes:** `outbox_waiting_idx` `(company_id, id)` where `published_at IS NULL`.
- **Row-level security:**
  - add (`outbox_add`): anyone, into the current company
  - read (`outbox_read`): only `system` (the relay, the clean-up job)
  - change (`outbox_change`): only `system`
  - delete (`outbox_remove`): only `system`
- **`snip_app` may:** read, add and delete; change only `published_at`.
- **Code:** `services/messaging/outbox.py`. The insert never uses `RETURNING`: that would need the right to read the
  row.

#### `processed_events`

Which messages each consumer already handled: the "do it once" check (FR-ID1). The mark and the work commit together.
_Migrations: 0016._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `consumer` | varchar(50) |  |  | Which consumer, e.g. `email`, `audit`, `trash.erase`. Lowercase. |
| `event_id` | varchar(26) |  |  | The message's ULID. |
| `company_id` | integer |  | `snip_company()` | The event's company. |
| `processed_at` | timestamptz |  | `now()` | When. Rows older than `PROCESSED_EVENTS_DAYS` (30) are deleted by the clean-up job. |

- **Keys:** primary key `(consumer, event_id)`.
- **Foreign keys:** `company_id` → `companies`, cascade.
- **Checks:**
  - `processed_events_consumer_shape`: `consumer ~ '^[a-z][a-z0-9_.-]*$'`
  - `processed_events_event_id_is_ulid`: `event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'`
- **Other indexes:** `processed_events_age_idx` `(company_id, processed_at)`.
- **Row-level security:**
  - read (`processed_events_read`): only `system`
  - add (`processed_events_add`): only `system`
  - delete (`processed_events_remove`): only `system`
- **`snip_app` may:** read, add and delete; never change.
- **Code:** `services/messaging/processed_events.py`.

#### `email_log`

Every email the worker tried to send: one row per email, made by its first attempt and updated by each after it. The
admin's Email log page reads it. Never the subject or body: they hold codes and one-time links. _Migrations: 0018._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | identity | Internal id. |
| `event_id` | varchar(26) |  |  | The `email.send` message's ULID. A Retry keeps it. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `user_id` | integer | yes |  | Who it was for, when it was for a person. |
| `template` | varchar(40) |  |  | Which email: `otp`, `reset`, `invite`, `welcome`, `password_changed`, `notice` or `digest` (`KINDS` in `services/notify/mailer.py`). |
| `recipient` | varchar(320) |  |  | The address it was sent to. |
| `priority` | smallint |  | `0` | 0–10, RabbitMQ's priority: 9 codes and resets; 5 invites, welcomes, password changes and notices; 1 digests and report notices (bulk). |
| `status` | varchar(10) |  |  | `sent`, `retrying` (waiting in a retry queue), `failed` (in `email.send.dlq`) or `queued` (an admin pressed Retry). |
| `attempts` | smallint |  | `0` | Attempts so far, of 4. A Retry sets it back to 0. |
| `last_response` | varchar(500) | yes |  | The mail server's last answer, e.g. `250 2.0.0 Ok`, or why it wasn't sent. |
| `next_try_at` | timestamptz | yes |  | When a `retrying` email is tried next. |
| `created_at` | timestamptz |  | `now()` | First attempt. |
| `updated_at` | timestamptz |  | `now()` | Last change. |
| `sent_at` | timestamptz | yes |  | When the mail server accepted it. |

- **Keys:** primary key `(id)`; unique `(event_id)`.
- **Foreign keys:**
  - `company_id` → `companies`, cascade
  - `user_id` → `users`, cascade
- **Checks:**
  - `email_log_event_id_is_ulid`: `event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'`
  - `email_log_numbers_sane`: `(attempts >= 0) AND ((priority >= 0) AND (priority <= 10))`
  - `email_log_status_known`: `status IN ('queued', 'sent', 'retrying', 'failed')`
- **Other indexes:**
  - `email_log_company_idx` `(company_id, id DESC)`
  - `email_log_failed_idx` `(company_id)` where `status = 'failed'`
  - `email_log_user_idx` `(user_id, template, id DESC)`
- **Row-level security:**
  - read (`email_log_read`): admins and `system`; a person their own rows (so a sign-in can say "we couldn't email your
    code")
  - add (`email_log_add`): only `system` (the email worker)
  - change (`email_log_change`): an admin (Retry) or `system`
- **`snip_app` may:** read and add; change only `attempts`, `last_response`, `next_try_at`, `sent_at`, `status`,
  `updated_at`; never delete.
- **Code:** `services/notify/email_worker.py` (writes), `routes/notify/emails.py` (the page and Retry).

#### `notifications`

One in-app notice for one person (FR-N1). One per person per event, however often the event is delivered (AC19).
_Migrations: 0020._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | identity | Internal id; the Notifications page pages by it. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `user_id` | integer |  |  | Who it's for. |
| `event_id` | varchar(26) |  |  | The event it tells about. |
| `type` | varchar(40) |  |  | The event type. |
| `title` | varchar(200) |  |  | The headline, e.g. who shared what with you. |
| `body` | varchar(500) |  | `''` | One more sentence. |
| `link` | varchar(300) | yes |  | A page of the app to open, e.g. `/shared`. |
| `read_at` | timestamptz | yes |  | Empty = unread. |
| `created_at` | timestamptz |  | `now()` | When it was made. |

- **Keys:** primary key `(id)`; unique `(user_id, event_id)`.
- **Foreign keys:**
  - `company_id` → `companies`, cascade
  - `user_id` → `users`, cascade
- **Other indexes:**
  - `notifications_company_id_fk_idx` `(company_id)`
  - `notifications_feed_idx` `(user_id, id DESC)`
  - `notifications_unread_idx` `(user_id)` where `read_at IS NULL`
- **Row-level security:**
  - read (`notifications_read`): your own; `system` any
  - add (`notifications_add`): only `system` (the notification worker)
  - change (`notifications_change`): your own (marking read)
- **`snip_app` may:** read and add; change only `read_at`; never delete.
- **Code:** `services/notify/notifications.py` (writes), `routes/notify/notifications.py` (reads, marks read).

#### `notification_prefs`

A person's choice for one kind of notice: in-app and/or email (FR-N2). No row = that kind's default (`KINDS` in
`services/notify/notifications.py`); choosing the default again deletes the row. _Migrations: 0020._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `user_id` | integer |  |  | Whose choice. |
| `event_type` | varchar(40) |  |  | Which kind of notice. Never `sign_in_code` or `password_reset`: those are always emailed. |
| `company_id` | integer |  | `snip_company()` | Their company. |
| `in_app` | boolean |  |  | Show it on the Notifications page. |
| `email` | boolean |  |  | Email it. |
| `updated_at` | timestamptz |  | `now()` | Last change. |

- **Keys:** primary key `(user_id, event_type)`.
- **Foreign keys:**
  - `company_id` → `companies`, cascade
  - `user_id` → `users`, cascade
- **Checks:** `notification_prefs_security_always_on`: `event_type NOT IN ('sign_in_code', 'password_reset')`.
- **Other indexes:**
  - `notification_prefs_company_id_fk_idx` `(company_id)`
- **Row-level security:**
  - read (`notification_prefs_read`): your own; `system` any (the notification worker)
  - add (`notification_prefs_add`): your own
  - change (`notification_prefs_change`): your own
  - delete (`notification_prefs_remove`): your own
- **`snip_app` may:** read, add and delete; change only `email`, `in_app`, `updated_at`.
- **Code:** `routes/notify/notifications.py`, `services/notify/notifications.py`.

#### `audit_log`

Who did what to what, and when: one row per event, written by the audit worker. Append-only: the app can add and read
rows, never change or delete them. Never delete rows here by hand either. _Migrations: 0020._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | identity | Internal id; the Audit log page pages by it. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `event_id` | varchar(26) |  |  | The event's ULID. One row per event, however often it's delivered (AC19). |
| `event` | varchar(100) |  |  | The event type. |
| `actor_id` | integer | yes |  | Who did it. Empty = Snip itself (a reminder) or nobody signed in (Forgot password). |
| `target` | varchar(100) | yes |  | What it was done to: `link:12`, `user:7`, `share:3`, `queue:<name>` … |
| `at` | timestamptz |  |  | When it happened (the event's `occurred_at`). |
| `details` | jsonb |  | `'{}'` | The rest of the event's payload. |

- **Keys:** primary key `(id)`; unique `(event_id)`.
- **Foreign keys:**
  - `actor_id` → `users`, set null
  - `company_id` → `companies`, cascade
- **Checks:** `audit_log_event_id_is_ulid`: `event_id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'`.
- **Other indexes:**
  - `audit_log_actor_id_fk_idx` `(actor_id)` where `actor_id IS NOT NULL`
  - `audit_log_company_idx` `(company_id, id DESC)`
- **Row-level security:**
  - read (`audit_log_read`): admins and `system`
  - add (`audit_log_add`): only `system` (the audit worker)
- **`snip_app` may:** read and add; never change or delete.
- **Code:** `services/admin/audit.py` (writes), `routes/admin/audit.py` (reads).

### Requests and reports

#### `idempotency_keys`

"I already did this request": `POST /links` and `POST /reports` with an `Idempotency-Key` header (FR-ID2). Saved in the
same transaction as the link or report it made, with the response; a repeat within 24 hours gets that response back and
makes nothing. _Migrations: 0019._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `user_id` | integer |  |  | Whose key. Keys are per person: one person's key never returns another's response. |
| `endpoint` | varchar(60) |  |  | `POST /links` or `POST /reports`. |
| `key` | varchar(255) |  |  | What the client sent: 1–255 visible ASCII characters, no spaces. |
| `company_id` | integer |  | `snip_company()` | Their company. |
| `request_hash` | varchar(64) |  |  | SHA-256 of the parsed body, keys sorted: the same request again, or a reused key (422)? |
| `status_code` | smallint | yes |  | The first response's status (201). |
| `response` | jsonb | yes |  | The first response, replayed as it was. |
| `created_at` | timestamptz |  | `now()` | When the first request came. |
| `expires_at` | timestamptz |  |  | Plus `IDEMPOTENCY_HOURS` (24). After that the key works as new, and the clean-up job deletes the row. |

- **Keys:** primary key `(user_id, endpoint, key)`.
- **Foreign keys:**
  - `company_id` → `companies`, cascade
  - `user_id` → `users`, cascade
- **Checks:**
  - `idempotency_keys_expire_later`: `expires_at > created_at`
  - `idempotency_keys_hash_is_sha256`: `request_hash ~ '^[0-9a-f]{64}$'`
  - `idempotency_keys_key_printable`: `key ~ '^[!-~]{1,255}$'`
- **Other indexes:** `idempotency_keys_expiry_idx` `(company_id, expires_at)`.
- **Row-level security:**
  - read (`idempotency_keys_read`): your own keys (not even admins see others'); `system` any (clean-up)
  - add (`idempotency_keys_add`): your own
  - change (`idempotency_keys_change`): your own
  - delete (`idempotency_keys_remove`): your own; `system` any
- **`snip_app` may:** read, add, change and delete.
- **Code:** `services/idempotency.py`.

#### `reports`

One report someone asked for (FR-RP1), and how far its build has got: queued → running → ready (a file to download for
`REPORT_LINK_DAYS`, 7) → expired; or failed (after 4 tries); or cancelled. The file is on disk at
`REPORTS_DIR/<company>/<id>.pdf|csv`, never in the database. _Migrations: 0021._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | identity | Also its place in line. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `requested_by` | integer |  |  | Whose report it is. |
| `schedule_id` | bigint | yes |  | The weekly schedule that made it, if one did. |
| `scheduled` | boolean |  | `false` | Made by a schedule (stays true after the schedule is stopped). |
| `kind` | varchar(10) |  | `'clicks'` | `clicks` (the click report), `links` or `shared` (the lists, as CSV: FR-RP7). |
| `workspace_id` | integer | yes |  | Which workspace. Empty = all of theirs. |
| `starts_on` | date | yes |  | First day of a click report, in `time_zone`. Set exactly for `clicks`. |
| `ends_on` | date | yes |  | Last day, included. |
| `time_zone` | varchar(64) |  | `'UTC'` | Where its days are counted, e.g. `Asia/Kolkata`. |
| `format` | varchar(3) |  |  | `pdf` or `csv`. The lists are always `csv`. |
| `filters` | jsonb |  | `'{}'` | The Links list's tab, search, tag and order (`kind = links`). |
| `email_me` | boolean |  | `true` | "Email me when it's ready". |
| `status` | varchar(10) |  | `'queued'` | Where it is (check below). |
| `progress` | smallint |  | `0` | 0–100, for the progress bar. |
| `step` | varchar(60) | yes |  | What the worker is doing, e.g. "building charts". |
| `attempts` | smallint |  | `0` | Tries so far (at most 4). |
| `error` | varchar(300) | yes |  | A short reason for people. The full one is only in the worker's log. |
| `next_try_at` | timestamptz | yes |  | Set while it waits for a retry. |
| `file_name` | varchar(200) | yes |  | What the download is called. |
| `file_bytes` | bigint | yes |  | Its size. |
| `created_at` | timestamptz |  | `now()` | When it was asked for. |
| `started_at` | timestamptz | yes |  | When its last try started. |
| `finished_at` | timestamptz | yes |  | When it became ready, failed or cancelled. |
| `expires_at` | timestamptz | yes |  | Ready time plus `REPORT_LINK_DAYS` (7); then the download answers 410. Set for every ready or expired one. |

- **Keys:** primary key `(id)`.
- **Foreign keys:**
  - `company_id` → `companies`, cascade
  - `(requested_by, company_id)` → `users (id, company_id)`, cascade
  - `schedule_id` → `report_schedules`, set null
  - `(workspace_id, company_id)` → `workspaces (id, company_id)`, cascade
- **Checks:**
  - `reports_clicks_have_days`: `(kind = 'clicks') = ((starts_on IS NOT NULL) AND (ends_on IS NOT NULL))`
  - `reports_days_in_order`: `ends_on >= starts_on`
  - `reports_format_known`: `format IN ('pdf', 'csv')`
  - `reports_kind_known`: `kind IN ('clicks', 'links', 'shared')`
  - `reports_lists_are_csv`: `(kind = 'clicks') OR (format = 'csv')`
  - `reports_progress_percent`: `(progress >= 0) AND (progress <= 100)`
  - `reports_ready_expires`: `(status NOT IN ('ready', 'expired')) OR (expires_at IS NOT NULL)`
  - `reports_status_known`: `status IN ('queued', 'running', 'ready', 'expired', 'failed', 'cancelled')`
- **Other indexes:**
  - `reports_company_id_fk_idx` `(company_id)`
  - `reports_mine_idx` `(requested_by, id DESC)`
  - `reports_schedule_id_fk_idx` `(schedule_id)` where `schedule_id IS NOT NULL`
  - `reports_waiting_idx` `(id)` where `status = 'queued'`
  - `reports_workspace_id_fk_idx` `(workspace_id)` where `workspace_id IS NOT NULL`
- **Row-level security:**
  - read (`reports_read`): your own; `system` any
  - add (`reports_add`): your own, or `system` (the scheduler)
  - change, for people (`reports_cancel`): only your own queued or running report, and only to `cancelled`
  - change (`reports_change`): `system` (the worker)
  - delete (`reports_remove`): only `system` (the clean-up job)
- **`snip_app` may:** read, add and delete; change only `attempts`, `error`, `expires_at`, `file_bytes`, `file_name`,
  `finished_at`, `next_try_at`, `progress`, `started_at`, `status`, `step`.
- **Code:** `routes/admin/reports.py`, `services/admin/reports.py`; `snip_reports_ahead()` gives the place in line.

#### `report_schedules`

"Repeat every Monday 08:00" (FR-RP6): each Monday at 08:00 in its `time_zone`, the scheduler makes a report of the week
before, as if the person had asked. _Migrations: 0021._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `id` | bigint |  | identity | Internal id. |
| `company_id` | integer |  | `snip_company()` | Its company. |
| `user_id` | integer |  |  | Whose schedule. |
| `workspace_id` | integer | yes |  | Which workspace. Empty = all of theirs. |
| `format` | varchar(3) |  |  | `pdf` or `csv`. |
| `email_me` | boolean |  | `true` | Email each report when it's ready. |
| `time_zone` | varchar(64) |  |  | Where "Monday 08:00" is. |
| `next_run_at` | timestamptz |  |  | The next Monday 08:00 there. |
| `last_run_at` | timestamptz | yes |  | When it last made a report. |
| `created_at` | timestamptz |  | `now()` | When it was set up. |

- **Keys:** primary key `(id)`; unique, empties counted as equal, `(user_id, workspace_id, format)`.
- **Foreign keys:**
  - `company_id` → `companies`, cascade
  - `(user_id, company_id)` → `users (id, company_id)`, cascade
  - `(workspace_id, company_id)` → `workspaces (id, company_id)`, cascade
- **Checks:** `report_schedules_format_known`: `format IN ('pdf', 'csv')`.
- **Other indexes:**
  - `report_schedules_company_id_fk_idx` `(company_id)`
  - `report_schedules_due_idx` `(next_run_at)`
  - `report_schedules_workspace_id_fk_idx` `(workspace_id)` where `workspace_id IS NOT NULL`
- **Row-level security:**
  - read (`report_schedules_read`): your own; `system` any
  - add (`report_schedules_add`): your own
  - change (`report_schedules_change`): only `system` (moving `next_run_at` on)
  - delete (`report_schedules_remove`): your own (Stop); `system` any
- **`snip_app` may:** read, add and delete; change only `last_run_at`, `next_run_at`.
- **Code:** `services/admin/reports.py` (`run_schedules()`); `snip_report_schedule_companies()` finds the due ones.

### Not company data

#### `rate_limits`

Rate-limit counters, used only with `RATE_LIMIT_BACKEND=postgres` (with `redis` the counters live in Redis and this
table stays empty). Every check is one `INSERT … ON CONFLICT … DO UPDATE SET hits = hits + 1`. Not company data: no
row-level security. See [`redis.md`](redis.md) for the rules. _Migrations: 0010._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `key` | varchar(200) |  |  | Which counter: the rule and who it counts (an IP, an email, a user, a code). |
| `window_start` | timestamptz |  |  | Start of the counter's time block. |
| `hits` | integer |  | `1` | Requests counted in that block. |

- **Keys:** primary key `(key, window_start)`.
- **Checks:** `rate_limits_hits_positive`: `hits > 0`.
- **Row-level security:** none.
- **`snip_app` may:** read, add, change and delete.
- **Code:** `services/rate_limit.py`; the clean-up job deletes blocks no rule reads any more.

#### `alembic_version`

Which migration the database is at. The app's role can't read it at all; only the owner (Alembic) uses it. _Migrations:
none (Alembic makes it)._

| Column | Type | Empty? | Default | What it holds |
|---|---|---|---|---|
| `version_num` | varchar(32) |  |  | The current revision, `0022`. |

- **Keys:** primary key `(version_num)`.
- **Row-level security:** none.
- **`snip_app` may:** nothing at all.
- **Code:** `alembic/env.py`.

## Functions

The 15 functions in the schema `public`. "Owner's" rights means `SECURITY DEFINER`: it sees past the policies,
so it must never return rows.

| Function | Returns | Rights | What it answers | Used by |
|---|---|---|---|---|
| `snip_company()` | integer | caller's | The current company: the `snip.company_id` setting, or empty. | every policy; the default of `company_id` |
| `snip_user()` | integer | caller's | The current person: `snip.user_id`, or empty. | policies about "your own" rows |
| `snip_role()` | text | caller's | The current role: `admin`, `coordinator`, `member`, `viewer` or `system`; or empty. | policies |
| `snip_role_rank(role text)` | integer | caller's | coordinator 3, member 2, viewer 1, anything else 0. | `workspace_members` policies |
| `snip_find(kind text, value text)` | (company_id integer, user_id integer) | owner's (definer) | Whose is this? Finds the company and person behind an email, Google id, session hash, link hash, OAuth code hash, client id, domain or company name, before any context exists. Ids only, never rows. | `database/tenant.py` (`person_by`, `find_owner`) |
| `snip_company_ids()` | set of integer | owner's (definer) | Every company's id. | jobs that visit each company in turn (`tenant.company_ids`) |
| `snip_code_taken(wanted text)` | boolean | owner's (definer) | Is this code used by any link on the platform, ignoring case? | `routes/links/links.py` (alias check, create) |
| `snip_link_by_code(wanted text)` | (id integer, company_id integer, destination varchar, in_trash boolean) | owner's (definer) | The redirect's lookup: id, company, destination and "in Trash" for one code, before the company is known. | `services/links/redirects.py` |
| `snip_shared_with_me(link integer)` | boolean | owner's (definer) | Is this link shared with me, unexpired, and am I still active? | the `links_read` policy |
| `snip_shared_workspace(ws integer)` | text | owner's (definer) | The name of a workspace I can't see but where a live link is shared with me. | `routes/links/links.py` |
| `snip_workspace_role(ws integer)` | text | owner's (definer) | My role in this workspace, or empty. | many policies (a policy can't read `workspace_members` while deciding about it) |
| `snip_workspace_has_coordinator(ws integer)` | boolean | owner's (definer) | Does this workspace have a coordinator? | the take-over rule in `workspace_members_add` |
| `snip_outbox_companies()` | set of integer | owner's (definer) | Companies with unsent outbox rows. Shows no rows. | the outbox relay |
| `snip_report_schedule_companies(p_now timestamp with time zone)` | set of integer | owner's (definer) | Companies with a report schedule due by the given time. | the report scheduler |
| `snip_reports_ahead(p_report bigint)` | integer | owner's (definer) | How many queued reports, in every company, are before this one ("3rd in line"). A number, never rows. | `services/admin/reports.py` |

## What removes rows

The clean-up job (`services/cleanup.py`, every 300 s in the worker) visits each company as `system`:

| Rows | Removed when |
|---|---|
| `sessions` | past `expires_at`, or idle longer than `SESSION_IDLE_MINUTES` |
| `login_otps`, `oauth_codes` | past `expires_at` |
| `magic_links` | reset links past `expires_at` (expired invites stay for the Users page) |
| `processed_events` | older than `PROCESSED_EVENTS_DAYS` (30) |
| `idempotency_keys` | past `expires_at` |
| `outbox` | sent more than `OUTBOX_KEEP_DAYS` (7) ago; unsent rows always stay |
| `reports` | the file of a ready report once `REPORT_LINK_DAYS` (7) pass (it becomes `expired`); reports older than `REPORTS_KEEP_DAYS` (30); reports still waiting after a day (failed) |
| `links` | in Trash for `TRASH_DAYS` + `TRASH_BACKSTOP_HOURS`: the safety net if the `trash.erase` message never came |
| `rate_limits` | blocks no rule reads any more |

Erasing a link takes its `clicks`, `link_events`, `link_shares` and `link_alerts` with it (cascade).

People are disabled, never deleted. The one place the app deletes people is the abandoned sign-up clean-up in
`routes/auth/signup.py`: a company that never got an active admin goes, people first, because `users.company_id` and
`oauth_clients.company_id` refuse to let a company go while anything points at it. If a person's row were deleted,
their own rows would go with it (cascade), and who-did-it columns (`invited_by`, `deleted_by`, `actor_id` …) would be
emptied.

## Looking at the schema yourself

Read the catalog as the owner, never data rows, and never print a connection URL. From the project root:

```bash
.venv/bin/python - <<'EOF'
import asyncio, asyncpg, config
from sqlalchemy.engine import make_url

async def main():
    url = make_url(config.MIGRATIONS_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    conn = await asyncpg.connect(url)
    for row in await conn.fetch("SELECT policyname, cmd, qual, with_check FROM pg_policies WHERE tablename = $1", "links"):
        print(dict(row))
    await conn.close()

asyncio.run(main())
EOF
```

Swap the query for what you need: `information_schema.columns` (columns), `pg_constraint` with
`pg_get_constraintdef(oid)` (keys and checks), `pg_indexes` (indexes), `information_schema.role_table_grants` and
`column_privileges` with `grantee = 'snip_app'` (grants), `pg_get_functiondef(oid)` (functions).

## Changing the schema

Follow [`migrations.md`](migrations.md). Then, in the same change: update `database/models.py`, this page, and, for
a new table with `company_id`, the `TENANT_TABLES` list in `tests/org/test_row_level_security.py` (its test fails
until the table has forced policies and is listed).
