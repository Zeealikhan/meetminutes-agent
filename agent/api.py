#!/usr/bin/env python3
"""
MeetMinutes API server (FastAPI).

Run:  python -m uvicorn agent.api:app --port 8000

Every request needs a Firebase ID token:
    Authorization: Bearer <token>
Without sign-in no meeting is visible, and each user sees only their own.
Admin endpoints additionally require the verified email to be listed in
the ADMIN_EMAILS server environment variable (see agent/auth.py).
"""
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .auth import current_claims, require_admin
from .storage import (
    admin_clients,
    admin_meetings,
    admin_overview,
    get_meeting_for_user,
    get_settings,
    init_db,
    put_settings,
    upsert_user,
    user_meetings,
)

app = FastAPI(title="MeetMinutes API")

# Exact origins only: the public site and local development. No wildcard,
# because requests carry Authorization headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://zeealikhan.github.io",
        "http://localhost:8765",
        "http://127.0.0.1:8765",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.on_event("startup")
def _startup():
    init_db()


def _signed_in_user(authorization):
    """Verify the token and return (users.id, firebase_uid)."""
    try:
        claims = current_claims(authorization)
    except Exception:
        raise HTTPException(401, "Please sign in to continue.")
    firebase_uid = claims["sub"]
    uid = upsert_user(
        firebase_uid,
        name=claims.get("name"),
        email=claims.get("email"),
    )
    return uid, firebase_uid


@app.get("/health")
def health():
    return {"ok": True, "service": "MeetMinutes"}


@app.get("/me/meetings")
def my_meetings(authorization: str = Header(None)):
    """The signed-in user's last 10 meetings."""
    uid, firebase_uid = _signed_in_user(authorization)
    return {"meetings": user_meetings(uid, 10, firebase_uid=firebase_uid)}


@app.get("/me/meetings/{meeting_id}")
def my_meeting(meeting_id: int, authorization: str = Header(None)):
    uid, firebase_uid = _signed_in_user(authorization)
    # Owner-scoped: another user's meeting id returns 404, not the meeting.
    meeting = get_meeting_for_user(meeting_id, uid, firebase_uid=firebase_uid)
    if not meeting:
        raise HTTPException(404, "Meeting not found.")
    return meeting


# --- Admin (allowlisted verified email required) ---------------------------

@app.get("/api/admin/overview")
def admin_overview_endpoint(_admin=Depends(require_admin)):
    return admin_overview()


@app.get("/api/admin/meetings")
def admin_meetings_endpoint(_admin=Depends(require_admin)):
    return {"meetings": admin_meetings()}


@app.get("/api/admin/clients")
def admin_clients_endpoint(_admin=Depends(require_admin)):
    return {"clients": admin_clients()}


class SettingsUpdate(BaseModel):
    values: dict


@app.get("/api/admin/settings")
def admin_settings_endpoint(_admin=Depends(require_admin)):
    return {"settings": get_settings()}


@app.put("/api/admin/settings")
def admin_settings_update(payload: SettingsUpdate, _admin=Depends(require_admin)):
    return {"settings": put_settings(payload.values)}
