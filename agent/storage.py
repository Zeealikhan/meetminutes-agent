#!/usr/bin/env python3
"""
Neon PostgreSQL storage — har client ki meetings cloud par save.

- meetings table: title, participants, transcript text, MOM text, date
- PDF file save karne ki zaroorat nahi: text se PDF har baar ban jati hai
- Har client ki pichli 10 meetings dashboard par dikhti hain
  (database me saari rehti hain, limit sirf dikhane par hai)

Setup: neon.tech par free project banao, connection string .env me
DATABASE_URL me daalo. Pehli baar chalane par table khud ban jayegi.
"""
import os
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT UNIQUE,
    plan TEXT DEFAULT 'Free pilot (7 days)',
    status TEXT DEFAULT 'Trial',
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS meetings (
    id SERIAL PRIMARY KEY,
    client_id INTEGER REFERENCES clients(id),
    title TEXT NOT NULL,
    participants TEXT,
    meet_link TEXT,
    transcript TEXT NOT NULL,
    mom TEXT NOT NULL,
    started_at TIMESTAMPTZ DEFAULT now(),
    duration_min INTEGER
);
"""


def _conn():
    import psycopg
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL set nahi hai. Neon ki connection string .env me daalo.")
    return psycopg.connect(url)


def init_db():
    with _conn() as conn:
        conn.execute(SCHEMA)
        conn.commit()


def save_meeting(title, participants, transcript, mom, meet_link="",
                 client_id=None, duration_min=None):
    with _conn() as conn:
        row = conn.execute(
            """INSERT INTO meetings
               (client_id, title, participants, meet_link, transcript, mom, duration_min)
               VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (client_id, title, participants, meet_link, transcript, mom, duration_min),
        ).fetchone()
        conn.commit()
        return row[0]


def last_meetings(limit=10, client_id=None):
    """Pichli N meetings (default 10) — dashboard ke liye."""
    q = """SELECT id, title, participants, started_at, duration_min
           FROM meetings {where} ORDER BY started_at DESC LIMIT %s"""
    where = "WHERE client_id = %s" if client_id else ""
    params = (client_id, limit) if client_id else (limit,)
    with _conn() as conn:
        rows = conn.execute(q.format(where=where), params).fetchall()
    return [{"id": r[0], "title": r[1], "participants": r[2],
             "started_at": r[3].isoformat() if r[3] else None,
             "duration_min": r[4]} for r in rows]


def get_meeting(meeting_id):
    with _conn() as conn:
        r = conn.execute(
            """SELECT id, title, participants, transcript, mom, started_at
               FROM meetings WHERE id = %s""", (meeting_id,)).fetchone()
    if not r:
        return None
    return {"id": r[0], "title": r[1], "participants": r[2],
            "transcript": r[3], "mom": r[4],
            "started_at": r[5].isoformat() if r[5] else None}


if __name__ == "__main__":
    init_db()
    print("Neon tables taiyaar hain:", datetime.now(timezone.utc).isoformat())
