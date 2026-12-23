# Database guardrails

_Checked against commit `121692a` on 2026-12-24._

Rules for the schema and the data. The details are in [`../database.md`](../database.md) and
[`../migrations.md`](../migrations.md).

### D1. Never edit, rename, delete or squash a migration

- **Why:** Alembic keeps only the name of the last migration a database ran (`alembic_version`), so it never runs
  an old one again. The 21 migrations are also the record of how Snip grew: the owner decided to keep them all.
- **If broken:** an edited migration changes new databases (the tests, Docker, the lab) but not the ones that
  already ran it, so they drift apart with no error. A renamed or deleted one breaks the chain, and
  `alembic upgrade` fails everywhere.
- **Safe way:** add a new `00NN_<what>.py` and try it up, down and up on a throwaway database first
  ([`../migrations.md`](../migrations.md), "Adding a migration, step by step").
- **Test:** `tests/conftest.py` migrates an empty database from `0001` on every run, so a broken chain fails at
  once. **No test notices an edited migration**: in a review, `git diff alembic/versions/` must only add files.

### D2. Every table with company data has `company_id` and forced row-level security

- **Why:** the policies are the last of the three checks that keep one company's rows from another (AC5, AC6).
  "Forced" means they hold even for the tables' owner role.
- **If broken:** a table without policies shows every company's rows to anyone who may read it, with no error.
- **Safe way:** in the migration, `company_id` (default `snip_company()`), a pair foreign key to its parent,
  `ENABLE` and `FORCE ROW LEVEL SECURITY`, a policy for each kind of access, and only the grants `snip_app` needs.
  Then add the table to `TENANT_TABLES` in `tests/org/test_row_level_security.py`.
- **Where:** migrations `0011` onward. `database/tenant.py` sets the context, transaction-local, for every query.
- **Test:** `test_every_table_with_company_data_has_forced_policies` fails for any table with `company_id` that's
  missing from `TENANT_TABLES` or has no forced policies.
  `test_company_b_sees_zero_rows_of_company_a_even_with_no_where_clause` and
  `test_settings_dont_leak_into_the_next_transaction` (same file) check them all.

### D3. The app connects only as `snip_app`, never as the owner

- **Why:** `snip_app` can't get around the policies (`NOBYPASSRLS`), create or change tables, or become another
  role. The owner sees everything.
- **If broken:** every query sees every company's data, and the policies do nothing.
- **Safe way:** `DATABASE_URL` is a login that's a member of `snip_app` (`python -m database.app_role` sets it
  up, after backing up `.env`). `MIGRATIONS_DATABASE_URL` is the owner, for Alembic and the tests' set-up only.
  Lookups made before the company is known go through `SECURITY DEFINER` functions that return as little as
  possible: `snip_find()` returns ids only.
- **Where:** `database/app_role.py`. `/health` reports `row_level_security` as `on (as <role>)`, or `OFF` when the
  app's role bypasses it.
- **Test:** `test_snip_app_is_an_ordinary_role`, `test_snip_app_cant` (it can't read `alembic_version`, create a
  table, turn the policies off or become the owner) and `test_snip_find_answers_with_ids_only`, all in
  `tests/org/test_row_level_security.py`. Every test request runs as a member of `snip_app`.

### D4. The audit log is append-only

- **Why:** it's the company's record of who did what. A record that can be changed proves nothing.
- **If broken:** history can be rewritten without a trace.
- **Safe way:** only the audit worker adds rows, as `system`. `snip_app` may `SELECT` and `INSERT`, nothing else.
  Never update or delete a row by hand, even as the owner. Rows leave only when their company is deleted
  (`ON DELETE CASCADE`).
- **Where:** migration `0020` (grants and policies), `services/admin/audit.py`.
- **Test:** `test_nobody_can_change_or_delete_an_audit_row_not_even_the_worker` (`tests/notify/test_notifications.py`).

### D5. Tests and the load lab never touch the development database

- **Why:** before every test the tables are emptied (`TRUNCATE`) and refilled; the lab adds millions of clicks.
- **If broken:** the development database is wiped.
- **Safe way:** run the tests only with `.venv/bin/pytest`: `tests/conftest.py` points every setting at a new
  `snip_test_<random>` before any app code loads. Run lab commands only through `loadtest/env.py`, which refuses
  anything but `snip_load`, Redis 14, the vhost `snip_test` and SMTP 11025. Never import `tests/helpers.py` outside
  pytest: `reset_and_seed()` empties whatever database `DATABASE_URL` names.
- **Where:** `tests/conftest.py`, `loadtest/env.py`.
- **Test:** the tests' Redis client asserts database 15 before emptying it. The Postgres side has no assert: it
  rests on `tests/conftest.py` setting the environment first. See [`environment.md`](environment.md).

### D6. Change the schema only with a migration

- **Why:** the tests, Docker and the lab build their databases from the migrations alone.
- **If broken:** a change made by hand in `psql` exists in one database; code that needs it works there and fails
  everywhere else.
- **Safe way:** a migration (D1). Back up the development database before running it or any risky data change
  ([`../working-rules.md`](../working-rules.md)).
- **Test:** every test run builds its database from the migrations, so code that needs a hand-made change fails
  there.
