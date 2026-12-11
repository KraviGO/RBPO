import argparse
from datetime import timedelta
from secrets import token_urlsafe

from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import token_digest
from app.config import settings
from app.db import engine, now
from app.models import Account, LoginSession, Workspace


def seed_support() -> None:
    config = settings()
    email = config.support_email
    password = config.support_password
    if not email or not password or len(password) < 12:
        raise SystemExit("Set TRANSCRIBO_SUPPORT_EMAIL and a password of at least 12 characters.")
    with Session(engine()) as db, db.begin():
        account = db.scalar(select(Account).where(Account.email == email.strip().lower()))
        if account:
            if not account.is_support:
                raise SystemExit("This email already belongs to a non-support account.")
            return
        db.add(Account(email=email.strip().lower(), password_hash=PasswordHasher().hash(password), is_support=True))


def seed_demo(email: str, pro: bool) -> str:
    token = token_urlsafe(32)
    with Session(engine()) as db, db.begin():
        email = email.strip().lower()
        account = db.scalar(select(Account).where(Account.email == email))
        if account is None:
            account = Account(email=email, pro_until=now() + timedelta(days=1) if pro else None)
            db.add(account)
            db.flush()
            db.add(Workspace(owner_id=account.id, personal=True))
        elif account.is_support or account.password_hash is not None:
            raise SystemExit("This email belongs to an existing non-demo account.")
        elif pro:
            account.pro_until = now() + timedelta(days=1)
        db.add(LoginSession(
            token_hash=token_digest(token), account_id=account.id, expires_at=now() + timedelta(hours=4),
        ))
    return token


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision data on a local study database.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("support")
    demo = commands.add_parser("demo")
    demo.add_argument("--email", required=True)
    demo.add_argument("--pro", action="store_true")
    args = parser.parse_args()
    if args.command == "support":
        seed_support()
    else:
        print(seed_demo(args.email, args.pro))


if __name__ == "__main__":
    main()
