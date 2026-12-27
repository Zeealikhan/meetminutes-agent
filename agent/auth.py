#!/usr/bin/env python3
"""Firebase Auth token verify karo — har user sirf apni meetings dekhe."""
import os, jwt
from jwt import PyJWKClient
from dotenv import load_dotenv
load_dotenv()
PROJECT = os.environ.get("FIREBASE_PROJECT_ID", "meetminutes-2e484")
_jwks = PyJWKClient("https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com")
def current_user(authorization):
    if not authorization or not authorization.startswith("Bearer "):
        raise ValueError("Login token missing")
    token = authorization.split(" ", 1)[1]
    key = _jwks.get_signing_key_from_jwt(token).key
    claims = jwt.decode(token, key, algorithms=["RS256"],
                        audience=PROJECT,
                        issuer=f"https://securetoken.google.com/{PROJECT}")
    return claims["sub"]
