import secrets
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import APIRouter, Depends, HTTPException, Response, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.access import AuthenticatedAccount, authenticated_account, token_digest, unauthorized
from app.db import now, session
from app.models import Account, LoginSession, Workspace

TTL_SECONDS = 3600
hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, type=Type.ID)
DUMMY_HASH = hasher.hash(secrets.token_urlsafe(32))
DB = Annotated[Session, Depends(session)]


class SafeValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                # Default validation responses can echo the submitted password.
                return JSONResponse(status_code=422, content={'detail': 'Invalid request'})
        return safe_handler


router = APIRouter(prefix='/auth', tags=['auth'], route_class=SafeValidationRoute)


class Registration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: EmailStr = Field(max_length=254)
    password: SecretStr = Field(min_length=12, max_length=128)


class Login(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: EmailStr = Field(max_length=254)
    password: SecretStr = Field(min_length=1, max_length=128)


class PublicUser(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    email: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = 'bearer'
    expires_in: int = TTL_SECONDS


def canonical_email(email: str) -> str:
    # Product policy: email is case-insensitive, including local part.
    return email.casefold()



@router.post('/register', response_model=PublicUser, status_code=201)
def register(data: Registration, db: DB):
    email = canonical_email(str(data.email))
    user = Account(email=email, password_hash=hasher.hash(data.password.get_secret_value()))
    db.add(user)
    try:
        db.flush()
        db.add(Workspace(owner_id=user.id, personal=True))
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.scalar(select(Account.id).where(Account.email == email)) is not None:
            raise HTTPException(409, 'Email already registered') from None
        raise
    db.refresh(user)
    return user


@router.post('/login', response_model=TokenResponse)
def login(data: Login, db: DB, response: Response):
    user = db.scalar(select(Account).where(Account.email == canonical_email(str(data.email))))
    allowed = user is not None and not user.is_support and user.password_hash is not None
    stored = user.password_hash if allowed else DUMMY_HASH
    password = data.password.get_secret_value()
    try:
        valid = hasher.verify(stored, password)
    except (VerificationError, InvalidHashError):
        valid = False
    if not allowed or not valid:
        raise unauthorized()
    if hasher.check_needs_rehash(stored):
        user.password_hash = hasher.hash(password)
    token = secrets.token_urlsafe(32)
    db.add(LoginSession(
        token_hash=token_digest(token), account_id=user.id, expires_at=now() + timedelta(seconds=TTL_SECONDS),
    ))
    db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return TokenResponse(access_token=token)


@router.get('/me', response_model=PublicUser)
def me(user: Annotated[AuthenticatedAccount, Depends(authenticated_account)]):
    return user
