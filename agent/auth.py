#!/usr/bin/env python3
"""Firebase Auth token verification.

Every user sees only their own meetings. Admin access is decided on the
server: the verified email in the Firebase ID token must be listed in the
ADMIN_EMAILS environment variable (comma-separated). No admin email is
hardcoded in this repository.
"""
import os

import jwt
from dotenv import load_dotenv
from fastapi import Header, HTTPException
from jwt import PyJWKClient

load_dotenv()

PROJECT = os.environ.get("FIREBASE_PROJECT_ID", "meetminutes-2e484")
_jwks = PyJWKClient(
    "https://www.googleapis.com/service_accounts/v1/jwk/"
    "securetoken@system.gserviceaccount.com"
)


def verify_token(token):
    """Verify a Firebase ID token and return its claims.

    Kept as a separate function so tests can replace it with a mock.
    """
    key = _jwks.get_signing_key_from_jwt(token).key
    return jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=PROJECT,
        issuer=f"https://securetoken.google.com/{PROJECT}",
    )


def current_claims(authorization):
    """Return the verified claims for an Authorization header value."""
    if not authorization or not authorization.startswith("Bearer "):
        raise ValueError("Login token is missing.")
    return verify_token(authorization.split(" ", 1)[1].strip())


def current_user(authorization):
    """Return the Firebase UID (sub) for an Authorization header value."""
    return current_claims(authorization)["sub"]


def admin_emails():
    """Admin allowlist from the server environment, lower-cased."""
    raw = os.environ.get("ADMIN_EMAILS", "")
    return {email.strip().lower() for email in raw.split(",") if email.strip()}


def require_admin(authorization: str = Header(None)):
    """FastAPI dependency: only allowlisted, email-verified admins pass.

    401 when the token is missing or invalid, 403 when the signed-in user
    is not an admin. Returns the verified claims on success.
    """
    try:
        claims = current_claims(authorization)
    except Exception:
        raise HTTPException(401, "Please sign in to continue.")
    email = (claims.get("email") or "").strip().lower()
    if not email or not claims.get("email_verified") or email not in admin_emails():
        raise HTTPException(403, "You do not have admin access.")
    return claims
