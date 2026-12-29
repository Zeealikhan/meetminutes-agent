#!/usr/bin/env python3
"""
Neon PostgreSQL storage over the serverless HTTP endpoint.

POST https://<host>/sql with header Neon-Connection-String, so it works
even where outbound port 5432 is blocked.

Users are keyed by firebase_uid (Firebase Auth). The old clerk_id column,
if present from an earlier deployment, is renamed by init_db().
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY, firebase_uid TEXT UNIQUE NOT NULL,
        name TEXT, email TEXT, phone TEXT,
        plan TEXT DEFAULT 'Free pilot (7 days)', status TEXT DEFAULT 'Trial',
        created_at TIMESTAMPTZ DEFAULT now())""",
    # Rename the pre-Firebase column on existing deployments.
    """DO $$ BEGIN
         IF EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'users' AND column_name = 'clerk_id')
            AND NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'users' AND column_name = 'firebase_uid')
         THEN ALTER TABLE users RENAME COLUMN clerk_id TO firebase_uid;
         END IF;
       END $$""",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS firebase_uid TEXT",
    """CREATE TABLE IF NOT EXISTS clients (
        id SERIAL PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE,
        plan TEXT DEFAULT 'Free pilot (7 days)', status TEXT DEFAULT 'Trial',
        created_at TIMESTAMPTZ DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS meetings (
        id SERIAL PRIMARY KEY, client_id INTEGER REFERENCES clients(id),
        title TEXT NOT NULL, participants TEXT, meet_link TEXT,
        transcript TEXT NOT NULL, mom TEXT NOT NULL,
        started_at TIMESTAMPTZ DEFAULT now(), duration_min INTEGER)""",
    "ALTER TABLE meetings ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
    "ALTER TABLE meetings ADD COLUMN IF NOT EXISTS firebase_uid TEXT",
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY, value TEXT,
        updated_at TIMESTAMPTZ DEFAULT now())""",
]


def _sql(query, params=None):
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Add the Neon connection string to the "
            "server environment."
        )
    host = urllib.parse.urlparse(url).hostname.replace("-pooler", "")
    req = urllib.request.Request(
        f"https://{host}/sql",
        data=json.dumps({"query": query, "params": params or []}).encode(),
        headers={
            "Content-Type": "application/json",
            "Neon-Connection-String": url,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Neon HTTP {e.code}: {e.read().decode()[:300]}")


def init_db():
    for q in SCHEMA:
        _sql(q)


def save_meeting(title, participants, transcript, mom, meet_link="",
                 client_id=None, duration_min=None, user_id=None,
                 firebase_uid=None):
    res = _sql(
        """INSERT INTO meetings
           (client_id, user_id, firebase_uid, title, participants, meet_link,
            transcript, mom, duration_min)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
        [client_id, user_id, firebase_uid, title, participants, meet_link,
         transcript, mom, duration_min],
    )
    return res["rows"][0]["id"]


def last_meetings(limit=10, client_id=None):
    if client_id:
        res = _sql(
            """SELECT id, title, participants, started_at, duration_min
               FROM meetings WHERE client_id=$1
               ORDER BY started_at DESC LIMIT $2""",
            [client_id, limit],
        )
    else:
        res = _sql(
            """SELECT id, title, participants, started_at, duration_min
               FROM meetings ORDER BY started_at DESC LIMIT $1""",
            [limit],
        )
    return res["rows"]


def get_meeting(meeting_id):
    """Unscoped lookup. Admin/internal use only; user endpoints must use
    get_meeting_for_user so one user can never read another's meeting."""
    res = _sql(
        """SELECT id, title, participants, transcript, mom, started_at
           FROM meetings WHERE id=$1""",
        [meeting_id],
    )
    return res["rows"][0] if res["rows"] else None


def get_meeting_for_user(meeting_id, user_id, firebase_uid=None):
    """Owner-scoped lookup: returns the meeting only if it belongs to the
    requesting user (by users.id, or by firebase_uid when recorded)."""
    res = _sql(
        """SELECT id, title, participants, transcript, mom, started_at
           FROM meetings
           WHERE id=$1 AND (user_id=$2 OR ($3::text IS NOT NULL AND firebase_uid=$3))""",
        [meeting_id, user_id, firebase_uid],
    )
    return res["rows"][0] if res["rows"] else None


def upsert_user(firebase_uid, name=None, email=None, phone=None):
    """Create the user on first login, or refresh profile fields.
    Returns users.id."""
    res = _sql(
        """INSERT INTO users (firebase_uid, name, email, phone)
           VALUES ($1,$2,$3,$4)
           ON CONFLICT (firebase_uid) DO UPDATE SET
             name=COALESCE(EXCLUDED.name, users.name),
             email=COALESCE(EXCLUDED.email, users.email),
             phone=COALESCE(EXCLUDED.phone, users.phone)
           RETURNING id""",
        [firebase_uid, name, email, phone],
    )
    return res["rows"][0]["id"]


def user_meetings(user_id, limit=10, firebase_uid=None):
    """Only this user's most recent meetings."""
    res = _sql(
        """SELECT id, title, participants, started_at, duration_min
           FROM meetings
           WHERE user_id=$1 OR ($3::text IS NOT NULL AND firebase_uid=$3)
           ORDER BY started_at DESC LIMIT $2""",
        [user_id, limit, firebase_uid],
    )
    return res["rows"]


# --- Admin data (only served behind require_admin) -------------------------

def admin_overview():
    """Counts computed from real rows; zeros when nothing exists yet."""
    res = _sql(
        """SELECT
             (SELECT COUNT(*) FROM meetings) AS meetings_completed,
             (SELECT COUNT(*) FROM clients) AS clients,
             (SELECT COUNT(*) FROM clients WHERE status='Trial') AS trials,
             (SELECT COUNT(*) FROM users) AS users"""
    )
    row = res["rows"][0] if res["rows"] else {}
    return {
        "meetings_completed": int(row.get("meetings_completed") or 0),
        "clients": int(row.get("clients") or 0),
        "trials": int(row.get("trials") or 0),
        "users": int(row.get("users") or 0),
    }


def admin_meetings(limit=50):
    res = _sql(
        """SELECT m.id, m.title, m.participants, m.started_at,
                  m.duration_min, u.email AS owner_email
           FROM meetings m LEFT JOIN users u ON u.id = m.user_id
           ORDER BY m.started_at DESC LIMIT $1""",
        [limit],
    )
    return res["rows"]


def admin_clients(limit=200):
    res = _sql(
        """SELECT c.id, c.name, c.email, c.plan, c.status, c.created_at,
                  COUNT(m.id) AS meetings
           FROM clients c LEFT JOIN meetings m ON m.client_id = c.id
           GROUP BY c.id ORDER BY c.created_at DESC LIMIT $1""",
        [limit],
    )
    return res["rows"]


def get_settings():
    res = _sql("SELECT key, value FROM settings ORDER BY key")
    return {row["key"]: row["value"] for row in res["rows"]}


def put_settings(values):
    for key, value in values.items():
        _sql(
            """INSERT INTO settings (key, value) VALUES ($1,$2)
               ON CONFLICT (key) DO UPDATE
                 SET value=EXCLUDED.value, updated_at=now()""",
            [str(key), None if value is None else str(value)],
        )
    return get_settings()


if __name__ == "__main__":
    init_db()
    print("Neon tables are ready:", datetime.now(timezone.utc).isoformat())
