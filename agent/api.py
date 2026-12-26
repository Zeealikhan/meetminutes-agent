#!/usr/bin/env python3
"""
MeetMinutes API server (FastAPI) — login ke peeche sab kuch.

Chalao:  python -m uvicorn agent.api:app --port 8000
Har request me Clerk ka token chahiye: Authorization: Bearer <token>
Bina login ke koi meeting nahi dikhti, aur har user ko sirf apni.
"""
from fastapi import FastAPI, Header, HTTPException
from .auth import current_user
from .storage import init_db, upsert_user, user_meetings, get_meeting

app = FastAPI(title="MeetMinutes API")

@app.on_event("startup")
def _startup():
    init_db()

def _uid(authorization):
    try:
        clerk_id = current_user(authorization)
    except Exception:
        raise HTTPException(401, "Login zaroori hai.")
    return upsert_user(clerk_id)

@app.get("/health")
def health():
    return {"ok": True, "service": "MeetMinutes"}

@app.get("/me/meetings")
def my_meetings(authorization: str = Header(None)):
    """Login user ki pichli 10 meetings."""
    uid = _uid(authorization)
    return {"meetings": user_meetings(uid, 10)}

@app.get("/me/meetings/{meeting_id}")
def my_meeting(meeting_id: int, authorization: str = Header(None)):
    uid = _uid(authorization)
    m = get_meeting(meeting_id)
    if not m:
        raise HTTPException(404, "Meeting nahi mili.")
    return m
