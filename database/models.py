"""The database tables, written as Python classes."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)


class Role(Base):
    """Four fixed rows: 1 admin, 2 maintainer, 3 user, 4 viewer."""

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(20), unique=True)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"))
    username: Mapped[str] = mapped_column(String(50))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))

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


class PasswordResetToken(Base):
    """The secret in a "forgot password" link. At most one per user: asking again replaces it,
    and using it deletes it. Only the SHA-256 hash is stored, never the token in the link."""

    __tablename__ = "password_reset_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # for the resend cooldown
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # created_at + RESET_LINK_MINUTES

    user: Mapped[User] = relationship(lazy="joined")
