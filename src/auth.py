import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from db.repository import DatabaseRepository

SESSION_COOKIE_NAME = "udang_session"
SESSION_DAYS = max(1, int(os.getenv("ADMIN_SESSION_DAYS", "7") or "7"))

auth_router = APIRouter(prefix="/auth", tags=["auth"])
auth_repo = DatabaseRepository()


# ---------------------------------------------------------------------------
# Password Hashing & Session Token Helpers (stdlib only)
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
    )
    return f"scrypt${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_hex, expected_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except ValueError:
        return False

    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
    )
    return hmac.compare_digest(derived, expected)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _set_session_cookie(response: Response, raw_token: str) -> None:
    secure_cookie = os.getenv("COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=secure_cookie,
        max_age=SESSION_DAYS * 86400,
        path="/",
    )


def _issue_session(response: Response, user_id: int) -> None:
    raw_token = secrets.token_urlsafe(32)
    expires_at = (datetime.utcnow() + timedelta(days=SESSION_DAYS)).isoformat(
        timespec="seconds"
    )
    auth_repo.create_admin_session(_hash_token(raw_token), user_id, expires_at)
    _set_session_cookie(response, raw_token)


def seed_admin_from_env() -> None:
    """Optionally seed an admin user from ADMIN_USERNAME and ADMIN_PASSWORD env vars."""
    username = os.getenv("ADMIN_USERNAME", "").strip().lower()
    password = os.getenv("ADMIN_PASSWORD", "").strip()
    if not username or not password:
        return
    if auth_repo.get_admin_by_username(username) is None:
        auth_repo.create_admin_user(username, hash_password(password))


def require_admin(request: Request) -> dict[str, Any]:
    """FastAPI dependency enforcing an authenticated admin session cookie."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    admin = auth_repo.get_admin_by_session_hash(_hash_token(raw_token))
    if not admin:
        raise HTTPException(status_code=401, detail="Session expired or invalid.")
    return admin


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------

class AuthCredentialsRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8, max_length=128)


# ---------------------------------------------------------------------------
# Auth Endpoints
# ---------------------------------------------------------------------------

@auth_router.get("/status")
def auth_status(request: Request) -> dict[str, Any]:
    needs_setup = not auth_repo.has_admin_user()
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    admin = (
        auth_repo.get_admin_by_session_hash(_hash_token(raw_token))
        if raw_token
        else None
    )
    return {
        "needs_setup": needs_setup,
        "authenticated": bool(admin),
        "username": admin["username"] if admin else None,
    }


@auth_router.post("/setup")
def setup_first_admin(
    payload: AuthCredentialsRequest,
    response: Response,
) -> dict[str, Any]:
    if auth_repo.has_admin_user():
        raise HTTPException(
            status_code=403,
            detail="Admin account already exists. Please sign in.",
        )
    if len(payload.password) < 8:
        raise HTTPException(
            status_code=400,
            detail="Password must be at least 8 characters long.",
        )
    user = auth_repo.create_admin_user(payload.username, hash_password(payload.password))
    _issue_session(response, user["id"])
    return {"authenticated": True, "username": user["username"]}


@auth_router.post("/login")
def login(payload: AuthCredentialsRequest, response: Response) -> dict[str, Any]:
    user = auth_repo.get_admin_by_username(payload.username)
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    _issue_session(response, user["id"])
    return {"authenticated": True, "username": user["username"]}


@auth_router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if raw_token:
        auth_repo.delete_admin_session(_hash_token(raw_token))
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"logged_out": True}


@auth_router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    full_user = auth_repo.get_admin_by_id(admin["id"])
    if not full_user or not verify_password(payload.current_password, full_user["password_hash"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    auth_repo.update_admin_password(admin["id"], hash_password(payload.new_password))
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    current_hash = _hash_token(raw_token) if raw_token else None
    auth_repo.delete_user_sessions(admin["id"], keep_token_hash=current_hash)
    return {"updated": True}
