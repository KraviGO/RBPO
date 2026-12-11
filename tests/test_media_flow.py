from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.models import Account, Plan
from app.seed import seed_support


def test_seeded_plans_and_support_password(database, monkeypatch):
    monkeypatch.setenv("TRANSCRIBO_SUPPORT_EMAIL", "support@example.test")
    monkeypatch.setenv("TRANSCRIBO_SUPPORT_PASSWORD", "test-password-for-argon2")
    settings.cache_clear()
    seed_support()
    seed_support()
    with Session(engine()) as db:
        plans = {plan.code: plan.monthly_minutes for plan in db.scalars(select(Plan))}
        support = db.scalar(select(Account).where(Account.is_support.is_(True)))
        assert plans == {"free": 30, "pro": 600}
        assert PasswordHasher().verify(support.password_hash, "test-password-for-argon2")
        assert support.password_hash != "test-password-for-argon2"
