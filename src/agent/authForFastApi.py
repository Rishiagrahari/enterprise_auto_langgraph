"""
Keycloak SSO Authentication for FastAPI.

Provides two auth modes:
  1. Browser SSO   — authorization code flow for Gradio UI (session cookie based)
  2. API JWT       — Bearer token validation for REST API endpoints

Usage in FastAPI routes:
    from authForFastApi import require_auth, require_session_user

    # Protect a REST API endpoint (Bearer token)
    @app.get("/api/data")
    def get_data(user = Depends(require_auth)):
        return {"user": user["preferred_username"]}

    # Protect a browser route (session cookie)
    @app.get("/dashboard")
    def dashboard(user = Depends(require_session_user)):
        return {"user": user["username"]}
"""

import os
from functools import lru_cache
from typing import Optional
from urllib.parse import urlencode

import httpx
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt

load_dotenv(override=True)

# ── Config ────────────────────────────────────────────────────────────────────

KEYCLOAK_URL    = os.getenv("KEYCLOAK_URL",          "http://localhost:8080")
REALM           = os.getenv("KEYCLOAK_REALM",        "enterpriseAutomation")
CLIENT_ID       = os.getenv("KEYCLOAK_CLIENT_ID",    "enterpriseAutoAgent")
CLIENT_SECRET   = os.getenv("KEYCLOAK_CLIENT_SECRET","")
REDIRECT_URI    = os.getenv("KEYCLOAK_REDIRECT_URI", "http://localhost:7861/callback")

_BASE   = f"{KEYCLOAK_URL}/realms/{REALM}/protocol/openid-connect"
AUTH_URL    = f"{_BASE}/auth"
TOKEN_URL   = f"{_BASE}/token"
JWKS_URL    = f"{_BASE}/certs"
LOGOUT_URL  = f"{_BASE}/logout"
USERINFO_URL= f"{_BASE}/userinfo"

bearer = HTTPBearer(auto_error=False)


# ── JWKS — fetch & cache Keycloak public keys ─────────────────────────────────

@lru_cache(maxsize=1)
def _get_jwks() -> dict:
    """
    Fetch Keycloak's public keys once and cache them.
    Keys change only when Keycloak rotates them (rare).
    """
    resp = httpx.get(JWKS_URL, timeout=10)
    resp.raise_for_status()
    return resp.json()


def _decode_token(token: str) -> dict:
    """
    Decode and validate a Keycloak JWT using its public key.
    Raises HTTPException 401 if token is invalid or expired.
    """
    try:
        jwks = _get_jwks()
        payload = jwt.decode(
            token,
            jwks,
            algorithms=["RS256"],
            # audience check is flexible — Keycloak may set 'account' or client_id
            options={"verify_aud": False},
        )
        return payload
    except JWTError as e:
        raise HTTPException(status_code=401, detail=f"Token validation failed: {e}")


# ── Mode 1: API Bearer token dependency ───────────────────────────────────────

def require_auth(
    credentials: HTTPAuthorizationCredentials = Depends(bearer),
) -> dict:
    """
    FastAPI dependency — validates Authorization: Bearer <token>.
    Use this on REST API endpoints.

    Returns the decoded JWT payload containing:
      preferred_username, email, realm_access.roles, sub, etc.
    """
    if not credentials:
        raise HTTPException(
            status_code=401,
            detail="Authorization header missing. Add: Authorization: Bearer <token>",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _decode_token(credentials.credentials)


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer),
) -> Optional[dict]:
    """
    Like require_auth but returns None instead of raising (for optional auth).
    """
    if not credentials:
        return None
    try:
        return _decode_token(credentials.credentials)
    except HTTPException:
        return None


def require_role(role: str):
    """
    Dependency factory — requires a specific Keycloak realm role.

    Usage:
        @app.get("/admin")
        def admin_only(user = Depends(require_role("admin"))):
            ...
    """
    def _check(user: dict = Depends(require_auth)) -> dict:
        roles = user.get("realm_access", {}).get("roles", [])
        if role not in roles:
            raise HTTPException(
                status_code=403,
                detail=f"Role '{role}' required. Your roles: {roles}",
            )
        return user
    return _check


# ── Mode 2: Browser SSO (authorization code flow) ────────────────────────────

def build_login_url(state: str = "home") -> str:
    """
    Build the Keycloak login page URL.
    Redirect the user's browser here to start SSO login.
    """
    params = {
        "client_id":     CLIENT_ID,
        "redirect_uri":  REDIRECT_URI,
        "response_type": "code",
        "scope":         "openid email profile",
        "state":         state,
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def exchange_code_for_token(code: str) -> dict:
    """
    Exchange the authorization code (from Keycloak callback) for access + refresh tokens.
    Called in the /callback route handler.
    """
    resp = httpx.post(
        TOKEN_URL,
        data={
            "grant_type":    "authorization_code",
            "client_id":     CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri":  REDIRECT_URI,
            "code":          code,
        },
        timeout=15,
    )
    if not resp.is_success:
        raise HTTPException(
            status_code=400,
            detail=f"Token exchange failed: {resp.text}",
        )
    return resp.json()


def build_logout_url(post_logout_redirect: str = "http://localhost:7861/login") -> str:
    """Build Keycloak logout URL that also clears the Keycloak session."""
    params = {
        "client_id":                CLIENT_ID,
        "post_logout_redirect_uri": post_logout_redirect,
    }
    return f"{LOGOUT_URL}?{urlencode(params)}"


# ── Session helpers (used by browser SSO middleware) ──────────────────────────

def get_session_user(request: Request) -> Optional[dict]:
    """Get the logged-in user dict from the session cookie. Returns None if not logged in."""
    return request.session.get("user")


def require_session_user(request: Request) -> dict:
    """
    FastAPI dependency — requires user to be logged in via browser SSO.
    Redirects to /login if not authenticated.
    Use this on browser-facing routes (not API routes).
    """
    user = get_session_user(request)
    if not user:
        raise HTTPException(
            status_code=307,
            headers={"Location": "/login"},
            detail="Not authenticated",
        )
    return user


# ── Quick test ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"Keycloak URL  : {KEYCLOAK_URL}")
    print(f"Realm         : {REALM}")
    print(f"Client ID     : {CLIENT_ID}")
    print(f"JWKS URL      : {JWKS_URL}")
    print(f"Login URL     : {build_login_url()}")
    print()
    print("Fetching JWKS to verify Keycloak is reachable...")
    try:
        keys = _get_jwks()
        print(f"  ✓ Got {len(keys.get('keys', []))} public key(s) from Keycloak")
    except Exception as e:
        print(f"  ✗ Failed: {e}")
        print("  Is Keycloak running at", KEYCLOAK_URL, "?")
