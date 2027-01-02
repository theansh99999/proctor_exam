from jose import JWTError, jwt
from passlib.context import CryptContext
from datetime import datetime, timedelta, timezone
import uuid
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
import os
import models
import database
from core.rbac import (
    PlatformRole,
    normalize_role,
    is_super_admin,
    is_org_admin,
    is_examiner_or_admin,
    is_candidate
)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# bcrypt hashes at most the first 72 bytes of a password and ignores the rest,
# so two different long passwords that share a 72-byte prefix both verify. The
# API refuses anything longer rather than accept a password it will silently cut.
MAX_PASSWORD_BYTES = 72


def password_length_error(password: str) -> str | None:
    """Return a message when a password is too long for bcrypt, else None."""
    if password is None:
        return "Password is required."
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return (
            f"Password is too long. Only the first {MAX_PASSWORD_BYTES} bytes are used for "
            f"hashing, so a longer password would be silently shortened - please use "
            f"{MAX_PASSWORD_BYTES} bytes or fewer."
        )
    return None
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/token")

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    raise Exception("CRITICAL: SECRET_KEY environment variable is not set! Please set it in .env file or system environment.")
if len(SECRET_KEY) < 32:
    raise Exception("ERROR: SECRET_KEY must be at least 32 characters long for security!")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
# Short access tokens + a rotating refresh token: a stolen access token is
# useless in half an hour, and the refresh token is single-use and bound to the
# user's revocation version.
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
REFRESH_TOKEN_TTL_DAYS = int(os.getenv("REFRESH_TOKEN_TTL_DAYS", "14"))

def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: timedelta | None = None):
    """Mint a token that can be revoked.

    `jti` gives logout something to deny, and `ver` binds the token to the
    user's revocation counter, so raising users.token_version invalidates every
    token minted before it (password change, role change, sign out everywhere).
    """
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=15)
    to_encode.setdefault("ver", 0)
    to_encode.update({"exp": expire, "iat": now, "jti": uuid.uuid4().hex})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

def create_refresh_token(user) -> str:
    """Mint a single-use refresh token for this user.

    It carries the same `ver` as an access token, so raising token_version ends
    the refresh chain too, and a `purpose` claim so it can never be used as an
    access token (or vice versa).
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.email,
        "role": getattr(user, "role", None),
        "ver": getattr(user, "token_version", 0) or 0,
        "purpose": "refresh",
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(days=REFRESH_TOKEN_TTL_DAYS),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_token_claims(token: str) -> dict | None:
    """Decode a token without raising: logout needs its jti and exp."""
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None


def is_token_revoked(payload: dict) -> bool:
    """True when the token's jti is on the denylist."""
    from core import token_revocation
    return token_revocation.is_revoked(payload.get("jti") or "")


def get_current_user_from_token(token: str, db: Session):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        if not token:
            raise credentials_exception
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    return get_user_from_claims(payload, db)


def get_user_from_claims(payload: dict, db: Session):
    """Load and validate the user a set of claims refers to.

    Shared by the HTTP dependency and the WebSocket handshake, so a socket and a
    request apply the same checks: existence, suspension, revocation and token
    version.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    email = payload.get("sub")
    if email is None:
        raise credentials_exception
    user = db.query(models.User).filter(models.User.email == email).first()
    if user is None:
        raise credentials_exception
    # A token is not a licence to keep working: suspending or deactivating an
    # account must take effect on the next request, not when the token expires.
    if getattr(user, "is_suspended", False) or not getattr(user, "is_active", True):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This account is suspended or inactive.")
    # Revocation, per session and per user (see core/token_revocation.py).
    if is_token_revoked(payload):
        raise credentials_exception
    token_version = payload.get("ver", 0)
    if user.token_version is not None and token_version != user.token_version:
        raise credentials_exception
    return user

def get_current_user_api(token: str = Depends(oauth2_scheme), db: Session = Depends(database.get_db)):
    return get_current_user_from_token(token, db)

def get_current_user_cookie(request: Request, db: Session = Depends(database.get_db)):
    token = request.cookies.get("access_token")
    if token and token.startswith("Bearer "):
        token = token.split(" ", 1)[1]

    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1]

    if not token:
        return None
    try:
        return get_current_user_from_token(token, db)
    except Exception:
        return None

def require_auth(request: Request, db: Session = Depends(database.get_db)):
    user = get_current_user_cookie(request, db)
    if not user:
        # A page gets the 303 to /login it has always got. A JSON caller gets a
        # 401 with a body it can read: a redirect is not an error, and a client
        # that followed it landed on an HTML page it could not parse.
        from core.api_contract import is_api_request
        if is_api_request(request):
            raise HTTPException(
                status_code=401,
                detail="Not authenticated",
                headers={"WWW-Authenticate": "Cookie"},
            )
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user

def require_teacher(request: Request, db: Session = Depends(database.get_db)):
    user = require_auth(request, db)
    if not is_examiner_or_admin(user):
        raise HTTPException(status_code=403, detail="Not authorized as teacher")
    return user

def require_student(request: Request, db: Session = Depends(database.get_db)):
    user = require_auth(request, db)
    if not is_candidate(user):
        raise HTTPException(status_code=403, detail="Not authorized as student")
    return user

def require_auth_api(request: Request, db: Session = Depends(database.get_db)):
    user = get_current_user_cookie(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return user

def require_student_api(request: Request, db: Session = Depends(database.get_db)):
    user = require_auth_api(request, db)
    if not is_candidate(user):
        raise HTTPException(status_code=403, detail="Not authorized as student")
    return user

def require_examiner_api(request: Request, db: Session = Depends(database.get_db)):
    user = require_auth_api(request, db)
    if not is_examiner_or_admin(user):
        raise HTTPException(status_code=403, detail="Not authorized as examiner/teacher")
    return user

def require_org_admin_api(request: Request, db: Session = Depends(database.get_db)):
    user = require_auth_api(request, db)
    if not is_org_admin(user):
        raise HTTPException(status_code=403, detail="Not authorized as organization admin")
    return user

def require_super_admin_api(request: Request, db: Session = Depends(database.get_db)):
    user = require_auth_api(request, db)
    if not is_super_admin(user):
        raise HTTPException(status_code=403, detail="Not authorized as super admin")
    return user
