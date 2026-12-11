from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, CheckConstraint, DateTime, Float, ForeignKey, Index, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Plan(Base):
    __tablename__ = "plans"

    code: Mapped[str] = mapped_column(String(12), primary_key=True)
    monthly_minutes: Mapped[int]
    max_duration_seconds: Mapped[int]
    video: Mapped[bool]
    srt: Mapped[bool]


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str | None]
    is_support: Mapped[bool] = mapped_column(default=False)
    pro_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    personal: Mapped[bool] = mapped_column(default=True)
    name: Mapped[str] = mapped_column(String(120), default="Личное пространство")

    __table_args__ = (
        Index("uq_workspace_personal_owner", "owner_id", unique=True, postgresql_where=personal.is_(True)),
    )


class Membership(Base):
    __tablename__ = "memberships"

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(12))

    __table_args__ = (CheckConstraint("role IN ('editor', 'viewer')", name="ck_membership_role"),)


class WorkspaceInvite(Base):
    __tablename__ = "workspace_invites"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12), default="active")

    __table_args__ = (
        CheckConstraint("role IN ('editor', 'viewer')", name="ck_invite_role"),
        CheckConstraint("status IN ('active', 'used', 'revoked')", name="ck_invite_status"),
    )


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"), index=True)
    media_type: Mapped[str] = mapped_column(String(8))
    size_bytes: Mapped[int]
    duration_seconds: Mapped[float] = mapped_column(Float)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    upload_id: Mapped[UUID] = mapped_column(ForeignKey("uploads.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12), default="queued")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_id: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (
        CheckConstraint("status IN ('queued', 'processing', 'ready', 'error')", name="ck_job_status"),
        CheckConstraint(
            "(status = 'processing' AND attempt_id IS NOT NULL AND lease_until IS NOT NULL) "
            "OR (status <> 'processing' AND attempt_id IS NULL AND lease_until IS NULL)",
            name="ck_job_lease",
        ),
        Index("ix_job_queue", "status", "created_at"),
        Index("ix_job_lease", "status", "lease_until"),
    )


class TranscriptVersion(Base):
    __tablename__ = "transcript_versions"

    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    segments: Mapped[list[dict]] = mapped_column(JSON)

    __table_args__ = (CheckConstraint("version > 0", name="ck_transcript_version"),)
