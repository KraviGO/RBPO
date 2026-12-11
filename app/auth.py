import hashlib
import secrets
import time
from typing import Annotated

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import APIRouter, Depends, HTTPException, Response, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.auth_models import User, AuthSession

TTL_SECONDS = 3600
hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, type=Type.ID)
DUMMY_HASH = hasher.hash(secrets.token_urlsafe(32))
bearer = HTTPBearer(auto_error=False)
DB = Annotated[Session, Depends(get_db)]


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
    email: EmailStr
    password: SecretStr = Field(min_length=12, max_length=128)


class Login(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: EmailStr
    password: SecretStr = Field(min_length=1, max_length=128)


class PublicUser(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = 'bearer'
    expires_in: int = TTL_SECONDS


def canonical_email(email: str) -> str:
    # Product policy: email is case-insensitive, including local part.
    return email.casefold()


def digest(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def unauthorized() -> HTTPException:
    return HTTPException(401, 'Invalid credentials', headers={'WWW-Authenticate': 'Bearer'})


@router.post('/register', response_model=PublicUser, status_code=201)
def register(data: Registration, db: DB):
    email = canonical_email(str(data.email))
    user = User(email=email, password_hash=hasher.hash(data.password.get_secret_value()))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.scalar(select(User.id).where(User.email == email)) is not None:
            raise HTTPException(409, 'Email already registered') from None
        raise
    db.refresh(user)
    return user


@router.post('/login', response_model=TokenResponse)
def login(data: Login, db: DB, response: Response):
    user = db.scalar(select(User).where(User.email == canonical_email(str(data.email))))
    stored = user.password_hash if user else DUMMY_HASH
    password = data.password.get_secret_value()
    try:
        valid = hasher.verify(stored, password)
    except (VerificationError, InvalidHashError):
        valid = False
    if user is None or not valid:
        raise unauthorized()
    if hasher.check_needs_rehash(stored):
        user.password_hash = hasher.hash(password)
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(token_hash=digest(token), user_id=user.id,
                       expires_at=int(time.time()) + TTL_SECONDS))
    db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return TokenResponse(access_token=token)


def get_current_user(db: DB, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    if credentials is None or credentials.scheme.lower() != 'bearer':
        raise unauthorized()
    token = credentials.credentials
    if len(token) != 43 or not token.isascii():
        raise unauthorized()
    user = db.scalar(select(User).join(AuthSession, AuthSession.user_id == User.id).where(
        AuthSession.token_hash == digest(token), AuthSession.expires_at > int(time.time())))
    if user is None:
        raise unauthorized()
    return user


@router.get('/me', response_model=PublicUser)
def me(user: Annotated[User, Depends(get_current_user)]):
    return user
