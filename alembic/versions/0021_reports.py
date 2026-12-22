"""Reports, built in the background (Phase 21; PRD FR-RP1–RP7, AC17, AC18).

    reports            one report someone asked for: what it covers, and how far its build has got
                       queued → running → ready (a file to download for 7 days) → expired (the file is deleted)
                       or failed (after 4 tries), or cancelled (by the person, while it waited or ran)
    report_schedules   "Repeat every Monday 08:00" (FR-RP6): the worker's scheduler makes a new report from it
                       every week, exactly as if the person had asked

    reports            id, company_id, requested_by, schedule_id, scheduled, kind, workspace_id, starts_on, ends_on, time_zone,
                       format, filters, email_me, status, progress, step, attempts, error, next_try_at, file_name,
                       file_bytes, created_at, started_at, finished_at, expires_at
    report_schedules   id, company_id, user_id, workspace_id, format, email_me, time_zone, next_run_at, last_run_at,
                       created_at. UNIQUE (user_id, workspace_id, format): one schedule per thing to repeat

kind: "clicks" is the click report (PDF with charts and tables, or CSV with every click) for a date range;
"links" and "shared" are the Links and Shared-with-me lists as CSV files (FR-RP7), built here instead of in
the request. The file itself is on disk (REPORTS_DIR/<company>/<report id>.pdf|csv), never in the database.

Who may do what (row-level security, inside one company as everywhere):
  reports            a person reads their own and adds their own (requested_by = them); they may change one of
                     their own only to cancel it while it waits or runs. The worker ("system") reads, adds
                     (scheduled reports), changes (status, progress …) and deletes (the clean-up job)
  report_schedules   a person reads, adds and deletes their own; the scheduler ("system") reads them and moves
                     next_run_at on
  snip_reports_ahead(id)              how many reports wait in line before this one ("3rd in line"): a number
  snip_report_schedule_companies(t)   which companies have a schedule due at time t (for the scheduler)
Both run with the owner's rights (SECURITY DEFINER) and return numbers only, never rows.

Run:   alembic upgrade head
Undo:  alembic downgrade 0020
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021"
down_revision = "0020"

APP_ROLE = "snip_app"
COMPANY = "company_id = snip_company()"
SYSTEM_IN_COMPANY = f"{COMPANY} AND snip_role() = 'system'"
WAITING = "('queued', 'running')"

POLICIES = {
    "report_schedules": [
        ("read", "SELECT", f"{COMPANY} AND (user_id = snip_user() OR snip_role() = 'system')", None),
        ("add", "INSERT", None, f"{COMPANY} AND user_id = snip_user()"),
        ("change", "UPDATE", SYSTEM_IN_COMPANY, SYSTEM_IN_COMPANY),
        ("remove", "DELETE", f"{COMPANY} AND (user_id = snip_user() OR snip_role() = 'system')", None),
    ],
    "reports": [
        ("read", "SELECT", f"{COMPANY} AND (requested_by = snip_user() OR snip_role() = 'system')", None),
        ("add", "INSERT", None, f"{COMPANY} AND (requested_by = snip_user() OR snip_role() = 'system')"),
        ("change", "UPDATE", SYSTEM_IN_COMPANY, SYSTEM_IN_COMPANY),
        # The person's only change: their own waiting or running report → cancelled. Nothing else.
        ("cancel", "UPDATE", f"{COMPANY} AND requested_by = snip_user() AND status IN {WAITING}",
         f"{COMPANY} AND requested_by = snip_user() AND status = 'cancelled'"),
        ("remove", "DELETE", SYSTEM_IN_COMPANY, None),
    ],
}
GRANTS = {
    "report_schedules": ["SELECT, INSERT, DELETE", "UPDATE (next_run_at, last_run_at)"],
    "reports": ["SELECT, INSERT, DELETE", "UPDATE (status, progress, step, attempts, error, next_try_at, file_name, "
                "file_bytes, started_at, finished_at, expires_at)"],
}


def company_column() -> sa.Column:
    return sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
                     server_default=sa.text("snip_company()"))


def upgrade():
    op.create_table(
        "report_schedules",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        company_column(),
        sa.Column("user_id", sa.Integer, nullable=False),
        sa.Column("workspace_id", sa.Integer),  # NULL: all theirs
        sa.Column("format", sa.String(3), nullable=False),
        sa.Column("email_me", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("time_zone", sa.String(64), nullable=False),  # "every Monday 08:00" where the person is
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        # The person and the workspace belong to the row's company (as links do, migration 0013).
        sa.ForeignKeyConstraint(["user_id", "company_id"], ["users.id", "users.company_id"],
                                ondelete="CASCADE", name="report_schedules_user_same_company"),
        sa.ForeignKeyConstraint(["workspace_id", "company_id"], ["workspaces.id", "workspaces.company_id"],
                                ondelete="CASCADE", name="report_schedules_workspace_same_company"),
        sa.CheckConstraint("format IN ('pdf', 'csv')", name="report_schedules_format_known"),
        # Ticking "Repeat" twice for the same thing keeps one schedule (NULL workspace = "all": still one).
        sa.UniqueConstraint("user_id", "workspace_id", "format", name="report_schedules_once",
                            postgresql_nulls_not_distinct=True),
    )
    op.create_index("report_schedules_due_idx", "report_schedules", ["next_run_at"])

    op.create_table(
        "reports",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        company_column(),
        sa.Column("requested_by", sa.Integer, nullable=False),
        sa.Column("schedule_id", sa.BigInteger, sa.ForeignKey("report_schedules.id", ondelete="SET NULL")),
        sa.Column("scheduled", sa.Boolean, nullable=False, server_default=sa.false()),  # made by a schedule
        sa.Column("kind", sa.String(10), nullable=False, server_default="clicks"),  # clicks / links / shared
        sa.Column("workspace_id", sa.Integer),  # NULL: all theirs
        sa.Column("starts_on", sa.Date),  # the click report's days, both included, in time_zone
        sa.Column("ends_on", sa.Date),
        sa.Column("time_zone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("format", sa.String(3), nullable=False),  # pdf / csv
        sa.Column("filters", JSONB, nullable=False, server_default="{}"),  # the Links list's tab, search, tag, order
        sa.Column("email_me", sa.Boolean, nullable=False, server_default=sa.true()),  # "Email me when it's ready"
        sa.Column("status", sa.String(10), nullable=False, server_default="queued"),
        sa.Column("progress", sa.SmallInteger, nullable=False, server_default="0"),  # 0–100, for the bar
        sa.Column("step", sa.String(60)),  # what the worker is doing now, e.g. "building charts"
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("error", sa.String(300)),  # a short reason for people; the full one is in the worker's log
        sa.Column("next_try_at", sa.DateTime(timezone=True)),  # set while it waits for a retry
        sa.Column("file_name", sa.String(200)),  # what the download is called
        sa.Column("file_bytes", sa.BigInteger),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),  # ready + 7 days: then the download answers 410
        sa.ForeignKeyConstraint(["requested_by", "company_id"], ["users.id", "users.company_id"],
                                ondelete="CASCADE", name="reports_person_same_company"),
        sa.ForeignKeyConstraint(["workspace_id", "company_id"], ["workspaces.id", "workspaces.company_id"],
                                ondelete="CASCADE", name="reports_workspace_same_company"),
        sa.CheckConstraint("kind IN ('clicks', 'links', 'shared')", name="reports_kind_known"),
        sa.CheckConstraint("format IN ('pdf', 'csv')", name="reports_format_known"),
        sa.CheckConstraint("kind = 'clicks' OR format = 'csv'", name="reports_lists_are_csv"),
        sa.CheckConstraint("(kind = 'clicks') = (starts_on IS NOT NULL AND ends_on IS NOT NULL)",
                           name="reports_clicks_have_days"),
        sa.CheckConstraint("ends_on >= starts_on", name="reports_days_in_order"),
        sa.CheckConstraint("status IN ('queued', 'running', 'ready', 'expired', 'failed', 'cancelled')",
                           name="reports_status_known"),
        sa.CheckConstraint("progress BETWEEN 0 AND 100", name="reports_progress_percent"),
        sa.CheckConstraint("status NOT IN ('ready', 'expired') OR expires_at IS NOT NULL", name="reports_ready_expires"),
    )
    op.create_index("reports_mine_idx", "reports", ["requested_by", sa.text("id DESC")])  # GET /reports
    # "3rd in line" counts the waiting ones only: a small index, since few wait at any moment.
    op.create_index("reports_waiting_idx", "reports", ["id"], postgresql_where=sa.text("status = 'queued'"))

    op.execute("""CREATE FUNCTION snip_reports_ahead(p_report bigint) RETURNS integer
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT count(*)::integer FROM reports WHERE status = 'queued' AND id < p_report $$""")
    op.execute("""CREATE FUNCTION snip_report_schedule_companies(p_now timestamptz) RETURNS SETOF integer
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
        AS $$ SELECT DISTINCT company_id FROM report_schedules WHERE next_run_at <= p_now ORDER BY 1 $$""")
    for function in ("snip_reports_ahead(bigint)", "snip_report_schedule_companies(timestamptz)"):
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO {APP_ROLE}")

    for table, policies in POLICIES.items():
        for grant in GRANTS[table]:
            op.execute(f"GRANT {grant} ON {table} TO {APP_ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        for name, command, using, check in policies:
            sql = f"CREATE POLICY {table}_{name} ON {table} FOR {command} TO {APP_ROLE}"
            if using:
                sql += f" USING ({using})"
            if check:
                sql += f" WITH CHECK ({check})"
            op.execute(sql)


def downgrade():
    op.execute("DROP FUNCTION snip_report_schedule_companies(timestamptz)")
    op.execute("DROP FUNCTION snip_reports_ahead(bigint)")
    op.drop_table("reports")
    op.drop_table("report_schedules")
