#!/usr/bin/env python3
"""
Neon PostgreSQL storage — HTTP driver (port 5432 band ho to bhi chalta hai).

Neon ka serverless HTTP endpoint use karta hai:
POST https://<host>/sql  header: Neon-Connection-String
Isliye firewall/Wi-Fi ke port block se farq nahi padta.
"""
import os, json, urllib.request, urllib.parse
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv()

SCHEMA = [
"""CREATE TABLE IF NOT EXISTS clients (
    id SERIAL PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE,
    plan TEXT DEFAULT 'Free pilot (7 days)', status TEXT DEFAULT 'Trial',
    created_at TIMESTAMPTZ DEFAULT now())""",
"""CREATE TABLE IF NOT EXISTS meetings (
    id SERIAL PRIMARY KEY, client_id INTEGER REFERENCES clients(id),
    title TEXT NOT NULL, participants TEXT, meet_link TEXT,
    transcript TEXT NOT NULL, mom TEXT NOT NULL,
    started_at TIMESTAMPTZ DEFAULT now(), duration_min INTEGER)""",
]

def _sql(query, params=None):
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL set nahi hai. Neon ki connection string .env me daalo.")
    host = urllib.parse.urlparse(url).hostname.replace("-pooler", "")
    req = urllib.request.Request(
        f"https://{host}/sql",
        data=json.dumps({"query": query, "params": params or []}).encode(),
        headers={"Content-Type": "application/json",
                 "Neon-Connection-String": url})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Neon HTTP {e.code}: {e.read().decode()[:300]}")

def init_db():
    for q in SCHEMA:
        _sql(q)

def save_meeting(title, participants, transcript, mom, meet_link="",
                 client_id=None, duration_min=None):
    res = _sql("""INSERT INTO meetings
        (client_id, title, participants, meet_link, transcript, mom, duration_min)
        VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id""",
        [client_id, title, participants, meet_link, transcript, mom, duration_min])
    return res["rows"][0]["id"]

def last_meetings(limit=10, client_id=None):
    if client_id:
        res = _sql("""SELECT id, title, participants, started_at, duration_min
            FROM meetings WHERE client_id=$1 ORDER BY started_at DESC LIMIT $2""",
            [client_id, limit])
    else:
        res = _sql("""SELECT id, title, participants, started_at, duration_min
            FROM meetings ORDER BY started_at DESC LIMIT $1""", [limit])
    return res["rows"]

def get_meeting(meeting_id):
    res = _sql("""SELECT id, title, participants, transcript, mom, started_at
        FROM meetings WHERE id=$1""", [meeting_id])
    return res["rows"][0] if res["rows"] else None

if __name__ == "__main__":
    init_db()
    print("Neon tables taiyaar hain:", datetime.now(timezone.utc).isoformat())
