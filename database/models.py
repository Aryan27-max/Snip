"""The database tables, written as Python classes.

    companies ─┐
               ├─< users >── roles
               │     │
               │     ├──< sessions      (one row per signed-in browser; the cookie holds the secret)
               │     ├──< login_otps    (one live 6-digit code per user per purpose)
               │     └──< magic_links   (one open invite link + one open reset link per user)
               │
               ├─< workspaces ─< links ─< clicks   (Phases 7–9: short links and their visits)
               │                       ├─< link_shares, link_alerts   (Phase 10: one link for a Viewer; limit alerts)
               │
               ├─< outbox, audit_log             (Phase 20: events waiting for RabbitMQ; who did what)
               ├─< notifications, notification_prefs >── users   (Phase 20: in-app notices; choices)
               ├─< reports, report_schedules >── users   (Phase 21: built in the background; every Monday)
               │
               └─< oauth_clients   (Snip Cloud projects: apps that use "Login with Snip")
                       ├──< oauth_redirect_uris   (where Snip may send the browser back)
                       ├──< project_members >── users   (who may sign in to the app: admin or viewer)
                       ├──< oauth_codes >── users        (one-time codes, 60 seconds, used once)
                       └──< oauth_consents >── users     (who already said "Allow" to this app)
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Identity, SmallInteger, String,
                        UniqueConstraint, Uuid, func, text)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Company(Base):
    """A tenant. Every user belongs to exactly one company."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)  # internal id, used by foreign keys
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True, default=uuid.uuid4)  # public id, goes in the JWT
    name: Mapped[str] = mapped_column(String(120), unique=True)
    domain: Mapped[str] = mapped_column(String(120), unique=True)  # "oracle.com" → company emails end in @oracle.com
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Role(Base):
    """Four fixed rows: 1 admin, 2 coordinator, 3 member, 4 viewer (renamed in migration 0006)."""

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(20), unique=True)


class User(Base):
    """A person in a company.

    Life of a user:
      1a. signed up  → a company's first admin: row exists with a password, is_active=False until they
                       type the 6-digit code we emailed (proves they own the inbox)
      1b. invited    → row exists, is_active=False, no password, until they open the emailed link
      2.  active     → can sign in with their work email
      3.  (optional) first "Continue with Google" → google_sub is saved, linking their Google account
      4.  (optional) disabled by an admin → is_active=False and disabled_at set: can't sign in by any path,
                       every session ended; the row stays (for audit). "Enable" makes them active again.

    email is the work email on the company's domain (riya@acme.in): sign-in, codes and links all use it.
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"))
    full_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(254), unique=True)  # work email, lowercase (CHECK in migration 0007)
    password_hash: Mapped[str | None] = mapped_column(String(255))  # bcrypt; NULL until an invited person sets one
    google_sub: Mapped[str | None] = mapped_column(String(255), unique=True)  # Google's id for them; NULL until their first Google sign-in
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    invited_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))  # NULL for a company's first admin
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL unless an admin disabled them
    disabled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    disabled_reason: Mapped[str | None] = mapped_column(String(200))  # what the admin typed, e.g. "Left the company"
    last_sign_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Shortcuts: user.company.name and user.role.name.
    # lazy="joined" loads them in the same query as the user.
    company: Mapped[Company] = relationship(lazy="joined")
    role: Mapped[Role] = relationship(lazy="joined")


class Session(Base):
    """One signed-in browser. The snip_session cookie holds a random secret; only its SHA-256 is here,
    so a copy of this table can't be used to sign in. See services/auth/sessions.py."""

    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context (database/tenant.py)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    signed_in_with: Mapped[str] = mapped_column(String(20))  # password, code, password+code, google, google+code, signup
    user_agent: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # created_at + SESSION_HOURS

    user: Mapped["User"] = relationship(lazy="joined")


class LoginOtp(Base):
    """An emailed 6-digit code. Its purpose says what it's for: signup, signin (code-only sign-in),
    second_step (after a correct password) or reset (forgot password). One live code per user per
    purpose: asking again replaces it, and a correct code deletes it."""

    __tablename__ = "login_otps"
    __table_args__ = (UniqueConstraint("user_id", "purpose"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context (database/tenant.py)
    purpose: Mapped[str] = mapped_column(String(20))
    code_hash: Mapped[str] = mapped_column(String(64))  # HMAC-SHA256 of the code, never the code itself
    attempts: Mapped[int] = mapped_column(default=0)  # wrong guesses so far
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # used for the resend cooldown
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # created_at + OTP_MINUTES


class MagicLink(Base):
    """The secret inside an emailed link. Two kinds (purpose):
      'invite' → sets the first password and activates the account (valid 24 h, 48 h or 7 days)
      'reset'  → an admin's "choose a new password" link             (valid 30 minutes)
    One row per user per purpose: a new link replaces the old row. A used or revoked link keeps its
    row (used_at / revoked_at), so the page can say why it no longer works.
    Only the SHA-256 hash is stored, never the token in the link."""

    __tablename__ = "magic_links"
    __table_args__ = (UniqueConstraint("user_id", "purpose"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context (database/tenant.py)
    purpose: Mapped[str] = mapped_column(String(10))  # 'invite' or 'reset'
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # for the resend cooldown
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))  # the admin who sent it
    note: Mapped[str | None] = mapped_column(String(300))  # the admin's personal note, shown in the invite email
    resends: Mapped[int] = mapped_column(default=0)  # "Resend" presses since resends_since (at most 5 a day)
    resends_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(lazy="joined", foreign_keys=[user_id])


# ---------------------------------------------------------------------------------------------
# Snip Cloud: Snip as a sign-in provider ("Login with Snip"), the same way Google is one for us.
# ---------------------------------------------------------------------------------------------


class OAuthClient(Base):
    """A Snip Cloud project: one outside app (like XYZ) that offers "Login with Snip".

    client_id is public: it travels in the browser link to Snip.
    The client secret is shown ONCE when the project is made; only its SHA-256 hash is kept.
    (Plain SHA-256 is enough: the secret is 32 random bytes, not a guessable password.)
    """

    __tablename__ = "oauth_clients"

    id: Mapped[int] = mapped_column(primary_key=True)  # internal id, used by foreign keys
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))  # the company that owns the project
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(100))  # "XYZ" → shown on the consent screen
    client_id: Mapped[str] = mapped_column(String(64), unique=True)  # public id, like Google's client ID
    client_secret_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of the secret, never the secret
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OAuthRedirectUri(Base):
    """An address Snip may send the browser back to after sign-in, e.g. http://localhost:3002/login/snip.
    Must match EXACTLY, so nobody can use Snip to send people (and codes) to their own site."""

    __tablename__ = "oauth_redirect_uris"
    __table_args__ = (UniqueConstraint("oauth_client_id", "uri"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    oauth_client_id: Mapped[int] = mapped_column(ForeignKey("oauth_clients.id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context (database/tenant.py)
    uri: Mapped[str] = mapped_column(String(500))


class ProjectMember(Base):
    """The allowlist: a Snip user who may sign in to the project's app, with a tag.
    The tag goes into the ID token as the "role" claim; the app decides what each tag may do."""

    __tablename__ = "project_members"
    __table_args__ = (
        UniqueConstraint("oauth_client_id", "user_id"),  # one tag per person per project
        CheckConstraint("role IN ('admin', 'viewer')", name="project_members_role_check"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    oauth_client_id: Mapped[int] = mapped_column(ForeignKey("oauth_clients.id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context (database/tenant.py)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(10))  # 'admin' or 'viewer'
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OAuthCode(Base):
    """The one-time code Snip hands back to the app after sign-in (handshake 1).

    Lives 60 seconds, works once (the row is deleted when it's swapped), and is tied to the
    client, the user, the exact redirect address, the PKCE challenge and the nonce.
    Only the SHA-256 hash of the code is stored."""

    __tablename__ = "oauth_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    oauth_client_id: Mapped[int] = mapped_column(ForeignKey("oauth_clients.id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context (database/tenant.py)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    redirect_uri: Mapped[str] = mapped_column(String(500))  # the swap must name the same address
    code_challenge: Mapped[str] = mapped_column(String(128))  # base64url(SHA-256(verifier)), S256 only
    nonce: Mapped[str] = mapped_column(String(255))  # copied into the ID token
    scope: Mapped[str] = mapped_column(String(100))  # what was allowed, e.g. "openid email profile"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # created_at + 60 seconds


class OAuthConsent(Base):
    """A person clicked "Allow" for this app once. Next time Snip skips the consent screen.
    Deleted with the project or the user. The allowlist (project_members) is still checked every time."""

    __tablename__ = "oauth_consents"
    __table_args__ = (UniqueConstraint("oauth_client_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    oauth_client_id: Mapped[int] = mapped_column(ForeignKey("oauth_clients.id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context (database/tenant.py)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RateLimit(Base):
    """One rate-limit counter for one fixed window (services/rate_limit.py; migration 0010).
    Only used with RATE_LIMIT_BACKEND=postgres. Old windows are deleted by the worker's clean-up."""

    __tablename__ = "rate_limits"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)  # "email:riya@acme.in", "ip:49.36.10.7", "user:12"
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    hits: Mapped[int] = mapped_column(default=1)


class Workspace(Base):
    """A group of links for one team or campaign (PRD FR-W1; migration 0012). Archiving keeps it, read-only."""

    __tablename__ = "workspaces"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), server_default=text("snip_company()"))
    name: Mapped[str] = mapped_column(String(60))
    description: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    members: Mapped[list["WorkspaceMember"]] = relationship(back_populates="workspace", cascade="all, delete-orphan")


class WorkspaceMember(Base):
    """One person in one workspace, with their role there: coordinator, member or viewer (never above their
    company role; Postgres checks that too)."""

    __tablename__ = "workspace_members"

    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context
    role: Mapped[str] = mapped_column(String(20))
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    workspace: Mapped[Workspace] = relationship(back_populates="members")
    user: Mapped["User"] = relationship(foreign_keys=[user_id])


class Link(Base):
    """A short link (PRD FR-L1; migration 0013). Trash = deleted_at set; erased 30 days later by the worker.
    The code never changes once made (the app's database role can't even UPDATE that column)."""

    __tablename__ = "links"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))  # from the request's context
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(40))
    destination: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str | None] = mapped_column(String(200))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(30)), server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    workspace: Mapped[Workspace] = relationship()
    owner: Mapped["User"] = relationship(foreign_keys=[owner_id])


class LinkEvent(Base):
    """One change to a link, with who made it ("every change is logged with your name")."""

    __tablename__ = "link_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    link_id: Mapped[int] = mapped_column(ForeignKey("links.id", ondelete="CASCADE"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(30))  # created / edited / owner_changed / trashed / restored / shared / unshared
    detail: Mapped[dict] = mapped_column(JSONB, server_default="{}")  # e.g. {"destination": [old, new]}
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped["User | None"] = relationship(foreign_keys=[user_id])


class Click(Base):
    """One visit to a short link (Phase 9, migration 0014). Written by the redirect (postgres mode) or by the
    worker from Kafka (redis mode). Never the visitor's IP address: only an HMAC of it."""

    __tablename__ = "clicks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    link_id: Mapped[int] = mapped_column(ForeignKey("links.id", ondelete="CASCADE"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    referrer: Mapped[str] = mapped_column(String(100), server_default="direct")  # instagram, google, a host, direct
    device: Mapped[str] = mapped_column(String(20), server_default="Other")  # iOS, Android, Windows, macOS, Linux, Other
    country: Mapped[str | None] = mapped_column(String(2))  # 2 letters, from the proxy's header (COUNTRY_HEADER)
    ip_hash: Mapped[str] = mapped_column(String(32))
    is_bot: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))  # link-preview bots: not counted
    event_id: Mapped[str | None] = mapped_column(String(26))  # its ULID from Kafka: saved once even if read twice (0017)


class LinkShare(Base):
    """One link shared with one active Viewer until an end date (PRD Option B, FR-S1–S5; migration 0015).
    Expired shares stop working by themselves: the read rule compares expires_at with now()."""

    __tablename__ = "link_shares"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    link_id: Mapped[int] = mapped_column(ForeignKey("links.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))  # the Viewer
    shared_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    link: Mapped[Link] = relationship()
    user: Mapped["User"] = relationship(foreign_keys=[user_id])
    sharer: Mapped["User | None"] = relationship(foreign_keys=[shared_by])


class LinkAlert(Base):
    """A link went over its per-code limit (5,000 a minute, all IPs) in this minute: its coordinators see it.
    Written once per link per minute by the redirect, as "system" (migration 0015)."""

    __tablename__ = "link_alerts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    link_id: Mapped[int] = mapped_column(ForeignKey("links.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20), server_default="code_limit")
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    link: Mapped[Link] = relationship()


class ProcessedEvent(Base):
    """One message a consumer has already handled (Phase 15, migration 0016; PRD FR-ID1, "processed_events").

    Brokers deliver at least once, so a message can arrive twice. Before doing the work, a consumer INSERTs
    (consumer, event_id) in the SAME transaction as the work: if the row was already there, it's a duplicate
    and nothing is done. Work and row are committed together, or neither is (services/messaging/processed_events.py)."""

    __tablename__ = "processed_events"

    consumer: Mapped[str] = mapped_column(String(50), primary_key=True)  # e.g. "email", "audit"
    event_id: Mapped[str] = mapped_column(String(26), primary_key=True)  # the event's ULID
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EmailLog(Base):
    """One email the worker tried to send (Phase 17, migration 0018; PRD FR-EM1, EM4): what, to whom, how many
    attempts, the SMTP server's last answer, when it's tried next. Never the subject or the body (codes, links)."""

    __tablename__ = "email_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(26), unique=True)  # the email.send message's ULID
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    user_id: Mapped[int | None]
    template: Mapped[str] = mapped_column(String(40))  # "otp", "invite", "digest" ...
    recipient: Mapped[str] = mapped_column(String(320))
    priority: Mapped[int] = mapped_column(SmallInteger, default=0)
    status: Mapped[str] = mapped_column(String(10))  # queued / sent / retrying / failed
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0)
    last_response: Mapped[str | None] = mapped_column(String(500))  # e.g. "250 OK" or "421 try later"
    next_try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IdempotencyKey(Base):
    """A request someone may send again (Phase 18, migration 0019; PRD FR-ID2): POST /links with an
    Idempotency-Key header. Saved in the same transaction as what the request created, with its response."""

    __tablename__ = "idempotency_keys"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(60), primary_key=True)  # "POST /links"
    key: Mapped[str] = mapped_column(String(255), primary_key=True)  # what the client sent
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    request_hash: Mapped[str] = mapped_column(String(64))  # sha256 of the body: same request, or a reused key?
    status_code: Mapped[int | None] = mapped_column(SmallInteger)
    response: Mapped[dict | None] = mapped_column(JSONB)  # the first response, replayed as it was
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Outbox(Base):
    """An event waiting to be sent to RabbitMQ (Phase 20, migration 0020; PRD FR-MQ6). Written in the same
    transaction as the change it tells about; the relay in the worker publishes it and sets published_at
    (services/messaging/outbox.py). So a crash between the commit and the publish loses nothing."""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    event_id: Mapped[str] = mapped_column(String(26), unique=True)
    type: Mapped[str] = mapped_column(String(100))  # link.shared, user.invited, trash.erase ...
    payload: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    exchange: Mapped[str] = mapped_column(String(20))  # snip.events, or snip.delay for a message that waits
    routing_key: Mapped[str] = mapped_column(String(100))
    delay_ms: Mapped[int | None] = mapped_column(BigInteger)  # how long it waits in RabbitMQ (trash.erase)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # the event's occurred_at
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL: not sent yet


class Notification(Base):
    """One in-app notice for one person (Phase 20, migration 0020; PRD FR-N1): the Notifications page.
    At most one per person per event (UNIQUE user_id, event_id), however often the event is delivered (AC19)."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    event_id: Mapped[str] = mapped_column(String(26))
    type: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(500), server_default="")
    link: Mapped[str | None] = mapped_column(String(300))  # a page of the app, e.g. /shared
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class NotificationPref(Base):
    """A person's choice for one kind of notice (Phase 20; PRD FR-N2): in-app and/or email. No row = the default
    of that kind (services/notify/notifications.py, KINDS). Sign-in codes and resets can't have a row: always on."""

    __tablename__ = "notification_prefs"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    in_app: Mapped[bool] = mapped_column(Boolean)
    email: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    """One event in the company's audit log (Phase 20; PRD "audit_log, append-only"): who did what to what, and
    when. The audit worker adds one row per event (UNIQUE event_id); the app can't change or delete rows."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    event_id: Mapped[str] = mapped_column(String(26), unique=True)
    event: Mapped[str] = mapped_column(String(100))  # the event type
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))  # None: Snip itself
    target: Mapped[str | None] = mapped_column(String(100))  # e.g. "link:12"
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    details: Mapped[dict] = mapped_column(JSONB, server_default="{}")


class ReportSchedule(Base):
    """"Repeat every Monday 08:00" (Phase 21, migration 0021; PRD FR-RP6): each Monday at 08:00 in the person's
    time zone, the worker's scheduler makes a report of the 7 days before, as if they had asked for it."""

    __tablename__ = "report_schedules"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))  # None: all theirs
    format: Mapped[str] = mapped_column(String(3))  # pdf / csv
    email_me: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    time_zone: Mapped[str] = mapped_column(String(64))
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    workspace: Mapped[Workspace | None] = relationship()


class Report(Base):
    """One report someone asked for (Phase 21, migration 0021; PRD FR-RP1–RP7), built by the report worker
    (services/admin/reports.py): queued → running (progress 0–100) → ready (the file, for 7 days) → expired; or failed
    after 4 tries; or cancelled. The file is on disk, never in the database."""

    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    company_id: Mapped[int] = mapped_column(server_default=text("snip_company()"))
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    schedule_id: Mapped[int | None] = mapped_column(ForeignKey("report_schedules.id", ondelete="SET NULL"))
    scheduled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))  # made by a schedule (FR-RP6)
    kind: Mapped[str] = mapped_column(String(10), server_default="clicks")  # clicks / links / shared
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))  # None: all theirs
    starts_on: Mapped[date | None] = mapped_column(Date)  # the click report's days, both included
    ends_on: Mapped[date | None] = mapped_column(Date)
    time_zone: Mapped[str] = mapped_column(String(64), server_default="UTC")
    format: Mapped[str] = mapped_column(String(3))  # pdf / csv
    filters: Mapped[dict] = mapped_column(JSONB, server_default="{}")  # the Links list's tab, search, tag, order
    email_me: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    status: Mapped[str] = mapped_column(String(10), server_default="queued")
    progress: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    step: Mapped[str | None] = mapped_column(String(60))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    error: Mapped[str | None] = mapped_column(String(300))
    next_try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    file_name: Mapped[str | None] = mapped_column(String(200))
    file_bytes: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    workspace: Mapped[Workspace | None] = relationship()
