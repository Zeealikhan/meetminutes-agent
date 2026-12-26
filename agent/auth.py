#!/usr/bin/env python3
"""
Clerk authentication — Google login + phone OTP.

Frontend (login.html) Clerk ka ready-made sign-in deta hai.
Backend yahan har request ke JWT token ko Clerk ki public key
(JWKS) se verify karta hai, phir user ki pehchan (sub = Clerk user id)
milti hai. Secret key kabhi frontend par nahi jati.

.env me chahiye:
  CLERK_PUBLISHABLE_KEY=pk_test_...   (public hai, website par ja sakti hai)
  CLERK_SECRET_KEY=sk_test_...        (secret, sirf server par)
  CLERK_JWKS_URL=https://<tumhara-clerk-domain>/.well-known/jwks.json
"""
import os
from functools import lru_cache
from dotenv import load_dotenv

load_dotenv()

@lru_cache(maxsize=1)
def _jwks_client():
    from jwt import PyJWKClient
    url = os.environ.get("CLERK_JWKS_URL")
    if not url:
        raise RuntimeError("CLERK_JWKS_URL set nahi hai. Clerk dashboard se lo.")
    return PyJWKClient(url)

def verify_token(token: str) -> dict:
    """Clerk session JWT verify karo. Sahi ho to claims, warna error."""
    import jwt
    key = _jwks_client().get_signing_key_from_jwt(token).key
    return jwt.decode(token, key, algorithms=["RS256"],
                      options={"verify_aud": False})

def current_user(authorization: str | None) -> str:
    """Authorization: Bearer <token> se Clerk user id nikalo."""
    if not authorization or not authorization.startswith("Bearer "):
        raise PermissionError("Login zaroori hai.")
    claims = verify_token(authorization[7:])
    return claims["sub"]
