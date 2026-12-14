"""The database tables, written as Python classes.

    companies ─┐
               ├─< users >── roles
               │     │
               │     ├──< login_otps    (one pending login code per user)
               │     └──< magic_links   (one open invite link + one open reset link per user)
               │
               └─< oauth_clients   (Snip Cloud projects: apps that use "Login with Snip")
                       ├──< oauth_redirect_uris   (where Snip may send the browser back)
                       ├──< project_members >── users   (who may sign in to the app: admin or viewer)
                       ├──< oauth_codes >── users        (one-time codes, 60 seconds, used once)
                       └──< oauth_consents >── users     (who already said "Allow" to this app)
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, Uuid, func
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
    """Four fixed rows: 1 admin, 2 maintainer, 3 user, 4 viewer."""

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(20), unique=True)


class User(Base):
    """A person in a company.

    Life of a user:
      1. invited   → row exists, is_active=False, no password, no company email
      2. activated → clicked the invite link and set a password:
                     is_active=True, company_email like ag2045@oracle.com is generated
      3. (optional) first "Continue with Google" → google_sub is saved, linking their Google account
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"))
    full_name: Mapped[str] = mapped_column(String(100))  # "Aryan Gupta" → initials "ag"
    username: Mapped[str] = mapped_column(String(50), unique=True)  # unique across the whole app
    personal_email: Mapped[str] = mapped_column(String(254), unique=True)  # real inbox: invites, codes, resets go here
    company_email: Mapped[str | None] = mapped_column(String(254), unique=True)  # what you log in with; NULL until activated
    password_hash: Mapped[str | None] = mapped_column(String(255))  # NULL until activated
    google_sub: Mapped[str | None] = mapped_column(String(255), unique=True)  # Google's id for them; NULL until their first Google sign-in
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    invited_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))  # NULL for a company's first admin
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Shortcuts: user.company.name and user.role.name.
    # lazy="joined" loads them in the same query as the user.
    company: Mapped[Company] = relationship(lazy="joined")
    role: Mapped[Role] = relationship(lazy="joined")


class LoginOtp(Base):
    """The 6-digit code emailed at login. At most one row per user (user_id is unique):
    a new login or resend replaces it, and a correct code deletes it."""

    __tablename__ = "login_otps"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    code_hash: Mapped[str] = mapped_column(String(64))  # HMAC-SHA256 of the code, never the code itself
    attempts: Mapped[int] = mapped_column(default=0)  # wrong guesses so far
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # used for the resend cooldown
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # created_at + OTP_MINUTES


class MagicLink(Base):
    """The secret inside an emailed link. Two kinds (purpose):
      'invite' → sets the first password and activates the account (valid 48 hours)
      'reset'  → sets a new password after "forgot password"          (valid 15 minutes)
    At most one open link per user per purpose. Using a link deletes it.
    Only the SHA-256 hash is stored, never the token in the link."""

    __tablename__ = "magic_links"
    __table_args__ = (UniqueConstraint("user_id", "purpose"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    purpose: Mapped[str] = mapped_column(String(10))  # 'invite' or 'reset'
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # for the resend cooldown
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(lazy="joined")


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
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
