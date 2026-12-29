"""Admin allowlist, 401/403 behaviour, and meeting owner-scoping (IDOR).

Token verification and storage are mocked; no network, no secrets.
Run: python -m pytest tests/test_admin_auth.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["ADMIN_EMAILS"] = "Admin@Example.com, second@example.com"

from fastapi.testclient import TestClient  # noqa: E402

from agent import api, auth  # noqa: E402

CLAIMS = {
    "admin-token": {
        "sub": "uid-admin",
        "email": "admin@example.com",
        "email_verified": True,
        "name": "Admin",
    },
    "user-token": {
        "sub": "uid-user",
        "email": "user@example.com",
        "email_verified": True,
        "name": "User",
    },
    "unverified-token": {
        "sub": "uid-unverified",
        "email": "admin@example.com",
        "email_verified": False,
    },
}


def fake_verify(token):
    if token not in CLAIMS:
        raise ValueError("invalid token")
    return CLAIMS[token]


auth.verify_token = fake_verify
api.init_db = lambda: None
api.admin_overview = lambda: {
    "meetings_completed": 0, "clients": 0, "trials": 0, "users": 0,
}
api.admin_meetings = lambda: []
api.admin_clients = lambda: []
api.get_settings = lambda: {}
api.put_settings = lambda values: values
api.upsert_user = lambda firebase_uid, name=None, email=None: {
    "uid-admin": 1, "uid-user": 2,
}[firebase_uid]
api.user_meetings = lambda uid, limit=10, firebase_uid=None: []

# Meeting 10 belongs to user id 2 only.
api.get_meeting_for_user = (
    lambda meeting_id, uid, firebase_uid=None:
    {"id": 10, "title": "Mine"} if meeting_id == 10 and uid == 2 else None
)

client = TestClient(api.app, raise_server_exceptions=False)
ADMIN = {"Authorization": "Bearer admin-token"}
USER = {"Authorization": "Bearer user-token"}


def test_admin_allowed_case_insensitive():
    r = client.get("/api/admin/overview", headers=ADMIN)
    assert r.status_code == 200
    assert r.json()["meetings_completed"] == 0


def test_non_admin_forbidden():
    r = client.get("/api/admin/overview", headers=USER)
    assert r.status_code == 403
    assert r.json()["detail"] == "You do not have admin access."


def test_unverified_admin_email_forbidden():
    r = client.get(
        "/api/admin/clients",
        headers={"Authorization": "Bearer unverified-token"},
    )
    assert r.status_code == 403


def test_missing_token_unauthorized():
    r = client.get("/api/admin/meetings")
    assert r.status_code == 401


def test_invalid_token_unauthorized():
    r = client.get(
        "/api/admin/settings",
        headers={"Authorization": "Bearer not-a-token"},
    )
    assert r.status_code == 401


def test_admin_settings_round_trip():
    r = client.put(
        "/api/admin/settings", headers=ADMIN,
        json={"values": {"announce_in_chat": "true"}},
    )
    assert r.status_code == 200
    assert r.json()["settings"] == {"announce_in_chat": "true"}
    r = client.put(
        "/api/admin/settings", headers=USER, json={"values": {}},
    )
    assert r.status_code == 403


def test_meeting_owner_scoping_idor():
    own = client.get("/me/meetings/10", headers=USER)
    assert own.status_code == 200
    other = client.get("/me/meetings/10", headers=ADMIN)
    assert other.status_code == 404
    assert other.json()["detail"] == "Meeting not found."


def test_cors_exact_origin_only():
    r = client.get(
        "/health", headers={"Origin": "https://zeealikhan.github.io"},
    )
    assert r.headers.get("access-control-allow-origin") == \
        "https://zeealikhan.github.io"
    r = client.get("/health", headers={"Origin": "https://evil.example"})
    assert r.headers.get("access-control-allow-origin") is None
