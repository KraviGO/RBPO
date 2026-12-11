"""Shared workspace persistence (SR-07)."""
from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Workspace(Base):
    __tablename__ = 'workspaces'
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    name: Mapped[str] = mapped_column(String(120))


class WorkspaceMember(Base):
    __tablename__ = 'workspace_members'
    __table_args__ = (CheckConstraint("role IN ('editor', 'viewer')", name='ck_member_role'),)
    workspace_id: Mapped[int] = mapped_column(ForeignKey('workspaces.id', ondelete='CASCADE'), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    role: Mapped[str] = mapped_column(String(10))


class WorkspaceInvite(Base):
    __tablename__ = 'workspace_invites'
    __table_args__ = (
        CheckConstraint("role IN ('editor', 'viewer')", name='ck_invite_role'),
        CheckConstraint("status IN ('active', 'used', 'revoked')", name='ck_invite_status'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey('workspaces.id', ondelete='CASCADE'), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), default='active')
