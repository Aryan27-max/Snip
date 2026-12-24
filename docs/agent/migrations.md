# Migrations

_Checked against commit `121692a` on 2026-12-23._

The schema is built by 22 Alembic migrations in `alembic/versions/`, `0001` to `0022`, one straight line: each file's
`down_revision` is the one before it. They are all kept on purpose, so anyone can see how the project grew. **Never
edit, rename, delete or squash one; fix forward with a new migration** (rule 4 in [`AGENTS.md`](../../AGENTS.md)).
What the result looks like today: [`database.md`](database.md).

## Running them

```bash
.venv/bin/alembic upgrade head      # apply every migration the database doesn't have yet
.venv/bin/alembic current           # which migration the database is at (0022)
.venv/bin/alembic history           # the whole chain
```

Run them from the project root (`alembic.ini` adds it to the path). How a run works:

- `alembic/env.py` connects with `MIGRATIONS_DATABASE_URL`, the tables' owner. `snip_app` (`DATABASE_URL`) can't
  change tables, so the app can never migrate itself.
- The whole run is one transaction. Postgres can undo table changes, so a migration that fails leaves the database
  as it was before the run.
- A new database also needs `python -m database.app_role` once, after the first `upgrade`: it gives `snip_app` its
  password ([`database.md`](database.md), "Two accounts").
- Docker: the `migrate` container runs `alembic upgrade head`, then `docker/set_app_password.py`, before the API and
  the worker start.
- The tests: every run makes a fresh database and applies all 22 migrations from `0001`, so the whole chain is tried
  on every run (`tests/conftest.py`).
- The load lab migrates its own database, `snip_load`, the same way (`loadtest/lab.py`).

## The 22 migrations

"Data" says what a migration did to rows that already existed. A migration with "none" only added or changed
structure.

| Rev | Name | What it added or changed | Data |
|---|---|---|---|
| `0001` | `initial_schema` | `companies`, `roles`, `users`, `login_otps`, `magic_links`. People then had a `username`, a personal email and a company email | adds the four roles |
| `0002` | `google_sub` | `users.google_sub`: Sign in with Google | none |
| `0003` | `snip_cloud_oauth` | `oauth_clients`, `oauth_redirect_uris`, `project_members`, `oauth_codes`: Login with Snip. The signing key is a PEM file, not in the database | none |
| `0004` | `oauth_consents` | `oauth_consents`: the consent screen shows once | none |
| `0005` | `oauth_code_scope` | `oauth_codes.scope`: the ID token carries only the claims the app asked for | none |
| `0006` | `rename_roles` | the PRD's role names: `maintainer` → `coordinator`, `user` → `member` | renames two `roles` rows; ids stay, so nobody's access changes |
| `0007` | `work_email_accounts` | one work `email` per person (required, unique, lowercase) instead of `username` and two emails | active people get their company email; people not yet active keep their invite address if it's on the company's domain, and are deleted otherwise (with their codes and links) |
| `0008` | `sessions_and_code_purposes` | `sessions` (server-side sign-in); `login_otps.purpose`, one live code per person per purpose | deletes every waiting code |
| `0009` | `admin_console_users` | disabling people (`disabled_at`, `disabled_by`, `disabled_reason`) and `last_sign_in_at`; invite and reset links kept after use (`used_at`, `revoked_at`, `sent_by`, `note`, resend counts); `invite` sign-ins | none |
| `0010` | `rate_limits` | `rate_limits`, the Postgres counters | none |
| `0011` | `row_level_security` | the role `snip_app`; `company_id` on every child table, with pair foreign keys; `snip_company()`, `snip_user()`, `snip_role()`, `snip_find()`, `snip_company_ids()`; forced policies on the 10 tables with company data of the time | fills in `company_id` on existing child rows from their parents |
| `0012` | `workspaces` | `workspaces`, `workspace_members`; `snip_workspace_role()`, `snip_workspace_has_coordinator()`, `snip_role_rank()` | none |
| `0013` | `links` | `links` (global codes, unique ignoring case; only some columns may change), `link_events`; `snip_code_taken()` | none |
| `0014` | `clicks` | `clicks`, with a `queue_id` for clicks that went through a Redis queue; `snip_link_by_code()` | none |
| `0015` | `shares_and_alerts` | `link_shares`, `link_alerts`; `snip_shared_with_me()`, `snip_shared_workspace()`; `links_read` also lets a Viewer see a link shared with them; `shared` and `unshared` history actions | none |
| `0016` | `processed_events` | `processed_events`: each consumer does a message once (Phase 15) | none |
| `0017` | `clicks_event_id` | `clicks.event_id` (a ULID, unique where set) replaces `queue_id`: clicks now travel through Kafka (Phase 16) | drops the `queue_id` values |
| `0018` | `email_log` | `email_log` (Phase 17) | none |
| `0019` | `idempotency_keys` | `idempotency_keys` (Phase 18) | none |
| `0020` | `outbox_notifications_audit` | `outbox`, `notifications`, `notification_prefs`, `audit_log`; `snip_outbox_companies()` (Phase 20) | none |
| `0021` | `reports` | `reports`, `report_schedules`; `snip_reports_ahead()`, `snip_report_schedule_companies()` (Phase 21) | none |
| `0022` | `foreign_key_indexes` | an index behind every foreign key (24, built `CONCURRENTLY`); drops `links_code_key`, which `links_code_lower_key` already covers | none |

Two turns are worth knowing when you read old code or old notes:

- **People were renamed and merged.** Before `0006` the roles were `maintainer` and `user`; before `0007` a person
  had a `username`, a `personal_email` and a `company_email`. Today there is one `email`, on the company's domain.
- **Clicks changed road.** `0014` saved clicks through a Redis queue (`queue_id`); `0017` moved them to Kafka
  (`event_id`). `REDIRECT_MODE=redis` now means: look links up in the Redis cache, and send clicks through Kafka.

### Going back down

Every migration has a `downgrade()`, and its docstring's `Undo:` line says what going back loses. Most only drop
what they added (with its rows). The ones that change rows:

| Down from | Loses or changes |
|---|---|
| `0007` → `0006` | usernames come back as `<name>_<id>`; both old emails get the work email |
| `0008` → `0007` | drops `sessions` (everyone signs in again) and deletes waiting codes |
| `0011` → `0010` | drops the policies, the functions, the `company_id` columns and `snip_app`'s rights; the role itself stays (it may have rights in other databases) |
| `0015` → `0014` | deletes the `shared` and `unshared` history rows |
| `0017` → `0016` | `queue_id` comes back empty; `event_id` values are lost |

Back up first ([`working-rules.md`](working-rules.md), "The database") and only go down on the owner's say-so.

## How a migration is written here

Copy the newest migration's shape. The house style, as in `0019` to `0021`:

1. **File and ids:** `NNNN_what_it_does.py`, with `revision = "NNNN"` and `down_revision` the previous number. Short
   numbers, not Alembic's random ids.
2. **The docstring comes first** and explains: what changes and why, a small sketch of the tables, who may do what,
   and the `Run:` and `Undo:` lines (with what undo loses). Cite the PRD's FR or AC ids.
3. **Tables** with `op.create_table`, every constraint named (`<table>_pkey`, `<table>_<what>_known`,
   `<table>_<parent>_same_company` …).
4. **Company data** gets `company_id` with `server_default=sa.text("snip_company()")` and a foreign key to
   `companies` with `ondelete="CASCADE"`, plus pair foreign keys to its parents.
5. **Grants, row-level security, policies and functions** are raw SQL through `op.execute`. Policies come from a
   small `POLICIES` list and are named `<table>_<name>`, `TO snip_app`. Grant only what the app uses: a
   column-level `GRANT UPDATE (…)` when only some columns may change.
6. **Definer functions** say `SECURITY DEFINER SET search_path = public, pg_temp`, return ids, a yes/no or a count
   (never rows), and get `REVOKE ALL … FROM PUBLIC` plus `GRANT EXECUTE … TO snip_app`.
7. **`downgrade()`** undoes it all, putting back any check or policy it replaced.

A new table with company data, shortened from `0019` and `0021`:

```python
"""things: <what they are for> (Phase NN; PRD FR-…).

Who may do what (row-level security, inside one company): a person reads and adds their own; "system" reads all.

Run:   alembic upgrade head
Undo:  alembic downgrade 0022   (drops things and every row in it)
"""
import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"

APP_ROLE = "snip_app"
COMPANY = "company_id = snip_company()"
POLICIES = [  # (name, command, USING, WITH CHECK)
    ("read", "SELECT", f"{COMPANY} AND (user_id = snip_user() OR snip_role() = 'system')", None),
    ("add", "INSERT", None, f"{COMPANY} AND user_id = snip_user()"),
]


def upgrade():
    op.create_table(
        "things",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
                  server_default=sa.text("snip_company()")),
        sa.Column("user_id", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id", "company_id"], ["users.id", "users.company_id"],
                                ondelete="CASCADE", name="things_user_same_company"),
    )
    op.execute(f"GRANT SELECT, INSERT ON things TO {APP_ROLE}")
    op.execute("ALTER TABLE things ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE things FORCE ROW LEVEL SECURITY")
    for name, command, using, check in POLICIES:
        sql = f"CREATE POLICY things_{name} ON things FOR {command} TO {APP_ROLE}"
        if using:
            sql += f" USING ({using})"
        if check:
            sql += f" WITH CHECK ({check})"
        op.execute(sql)


def downgrade():
    op.drop_table("things")  # its policies and grants go with it
```

Write migrations by hand. `alembic revision --autogenerate` compares only tables, columns and some constraints with
`database/models.py`: it knows nothing of policies, grants, functions or `FORCE`, and may suggest dropping things the
models don't describe.

## Adding a migration, step by step

1. **Back up the development database** with the script in [`working-rules.md`](working-rules.md).
2. **Write `alembic/versions/00NN_<what>.py`** in the house style above, with its `downgrade()`.
3. **Update `database/models.py`** to match.
4. **Try it on a throwaway database first:** up, down one, and up again. This makes `snip_migration_try`, runs
   Alembic against it, and drops it; the development database isn't touched, and no URL is printed:

   ```bash
   .venv/bin/python - <<'EOF'
   import asyncio, os, subprocess
   import asyncpg
   from sqlalchemy.engine import make_url
   import config

   TRY = "snip_migration_try"  # a throwaway database: made here, dropped at the end
   owner = make_url(config.MIGRATIONS_DATABASE_URL)

   async def admin(sql: str) -> None:
       conn = await asyncpg.connect(owner.set(drivername="postgresql").render_as_string(hide_password=False))
       await conn.execute(sql)
       await conn.close()

   asyncio.run(admin(f'DROP DATABASE IF EXISTS "{TRY}"'))
   asyncio.run(admin(f'CREATE DATABASE "{TRY}"'))
   env = {**os.environ, "MIGRATIONS_DATABASE_URL": owner.set(database=TRY).render_as_string(hide_password=False)}
   try:
       for step in (["upgrade", "head"], ["downgrade", "-1"], ["upgrade", "head"]):
           subprocess.run([".venv/bin/alembic", *step], env=env, check=True, capture_output=True)
           print("alembic", *step, "worked")
   finally:
       asyncio.run(admin(f'DROP DATABASE IF EXISTS "{TRY}"'))
   EOF
   ```

   It works because a variable already in the environment wins over `.env` (`config.py` loads `.env` without
   overriding). On a failure, rerun the failing step without `capture_output=True` to see Alembic's message.
5. **Run the tests** (first check no load-lab drill is running: [`working-rules.md`](working-rules.md), "Tests").
   They migrate a fresh database from `0001`, so a broken chain fails at once.
6. **Then migrate the development database:** `.venv/bin/alembic upgrade head`.
7. **Update the docs in the same change:** [`database.md`](database.md) (the table, its columns, keys, policies and
   grants, and the facts table), this page's list, and, for a new table with `company_id`, the `TENANT_TABLES` list
   in `tests/org/test_row_level_security.py`.

## Tests that run migrations

| Test | What it proves |
|---|---|
| `tests/conftest.py` (every run) | all 22 migrations apply, in order, to an empty database |
| `tests/org/test_roles.py`, `test_migration_0006_renames_back_and_forth_keeping_ids` | down to `0005` gives the old role names with the same ids; up again gives the PRD's names |
| `tests/auth/test_signup.py`, `test_migration_0007_carries_people_over_and_drops_outside_invites` | old-shape people come through `0007` with their work email; an invite to an outside address is dropped; an uppercase email is refused |
| `tests/auth/test_sessions.py`, `test_migration_0008_down_and_up` | `sessions` goes and comes back; unknown code purposes and non-hash session tokens are refused |
| `tests/org/test_row_level_security.py` | the result of `0011` onward: every table with `company_id` has forced policies, and `snip_app` can't get around them |

These go down and up only in the tests' own throwaway database. Each one ends with `upgrade head` in a `finally`, so
the database is always left migrated.

## Never

- Edit, rename, delete or squash a migration that exists.
- Change the schema by hand in `psql`: a fresh database (the tests, Docker, the load lab) would not have it.
- Give `snip_app` ownership, `BYPASSRLS`, `CREATE` or a superuser's rights.
- Add a table with company data without `ENABLE` and `FORCE ROW LEVEL SECURITY` and its policies.
- Go down on the development database without a backup and the owner's yes.
