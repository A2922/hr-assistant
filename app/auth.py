import hashlib
import hmac
import os
import time

import jwt
from dotenv import load_dotenv
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash

load_dotenv()

SECRET = os.getenv("JWT_SECRET", "dev-only-change-me")
ALGORITHM = "HS256"
TOKEN_LIFETIME_SECONDS = 8 * 3600

_hasher = PasswordHash.recommended()  # argon2
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return _hasher.verify(password, password_hash)


def hash_reset_code(user_id: int, code: str) -> str:
    payload = f"password-reset:{user_id}:{code}".encode()
    return hmac.new(SECRET.encode(), payload, hashlib.sha256).hexdigest()


def create_token(user: dict) -> str:
    payload = {
        "sub": str(user["id"]),
        "username": user["username"],
        "role": user["role"],
        "auth_version": user.get("auth_version", 0),
        "exp": int(time.time()) + TOKEN_LIFETIME_SECONDS,
    }
    return jwt.encode(payload, SECRET, algorithm=ALGORITHM)


def get_current_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict:
    """The role ALWAYS comes from the signed token, never from the request body."""
    if creds is None:
        raise HTTPException(status_code=401, detail="Not logged in")
    try:
        data = jwt.decode(creds.credentials, SECRET, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    from app import db

    auth_state = db.get_user_auth_state(int(data["sub"]))
    if auth_state is None or not auth_state["is_active"]:
        raise HTTPException(status_code=401, detail="Account is inactive")
    if data.get("auth_version", 0) != auth_state["auth_version"]:
        raise HTTPException(status_code=401, detail="Password changed. Please sign in again.")
    return {"id": int(data["sub"]), "username": data["username"], "role": data["role"]}


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Admins only")
    return user
