#!/usr/bin/env python3
"""
MeetMinutes Live — local server.

Dashboard (browser page) ko asli agent se jodta hai:
- Page par Meet link daalo -> ye server meet_bot.py chala kar agent ko
  Google Meet me bhejta hai.
- Meeting ke baad transcript + MOM isi server se page par milta hai.

Chalao:
  python server.py
Phir browser me kholo: http://localhost:8765

Pehli baar Google login save karna zaroori hai:
  python meet_bot.py --login
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from urllib.parse import unquote, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
MEETINGS_DIR = os.path.join(BASE, "meetings")
PORT = 8765

state = {"status": "idle", "message": "Waiting for a meeting link.",
         "transcript": "", "mom": "", "link": ""}
proc = None
agent_thread = None
agent_started_at = None
lock = threading.Lock()
STATIC_ROOTS = [
    os.path.normpath(os.path.join(BASE, "..")),          # repo root: index/login/admin.html
    os.path.normpath(os.path.join(BASE, "..", "web")),   # local web/ layout
    BASE,
]


def set_state(**kw):
    with lock:
        state.update(kw)


def refresh_state():
    """Clear a stale joining/live state when its worker thread has died."""
    global proc, agent_thread, agent_started_at
    with lock:
        if state["status"] not in ("joining", "live"):
            return dict(state)
        thread_alive = agent_thread is not None and agent_thread.is_alive()
        proc_alive = proc is not None and proc.poll() is None
        # A live worker may briefly have no proc while it starts/finalises.
        if thread_alive:
            return dict(state)
        # Thread is gone (or was never recorded): the agent cannot still be
        # in the meeting, whatever the saved status says.
        if proc_alive:
            try:
                proc.terminate()
            except Exception:
                pass
        proc = None
        agent_thread = None
        agent_started_at = None
        state.update(
            status="idle",
            message="Agent is ready. Paste a Meet link to send it to a meeting.",
            link="",
        )
        return dict(state)


def reset_agent():
    """Force-reset stuck agent state, stopping its process if one remains."""
    global proc, agent_thread, agent_started_at
    with lock:
        running_proc = proc
        proc = None
        agent_thread = None
        agent_started_at = None
        state.update(
            status="idle",
            message="Agent reset. Paste a Meet link to send it to a meeting.",
            transcript="", mom="", link="",
        )
    if running_proc is not None and running_proc.poll() is None:
        try:
            running_proc.terminate()
            running_proc.wait(timeout=5)
        except Exception:
            try:
                running_proc.kill()
            except Exception:
                pass
    return refresh_state()


def run_agent(link):
    global proc, agent_thread, agent_started_at
    set_state(status="joining",
              message="Agent is joining the meeting. If the host must approve, "
                      "please admit “MeetMinutes Agent” in Google Meet.",
              transcript="", mom="", link=link)
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.join(BASE, "meet_bot.py"), link],
            cwd=BASE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace")
        out_lines = []
        for line in proc.stdout:
            out_lines.append(line.rstrip())
            if "sun raha hai" in line or "listening" in line.lower():
                set_state(status="live",
                          message="Agent is in the meeting and listening. "
                                  "Captions are being saved as transcript.")
        proc.wait()
        # Sabse nayi transcript + MOM file padho
        transcript = mom = ""
        if os.path.isdir(MEETINGS_DIR):
            files = sorted(os.listdir(MEETINGS_DIR))
            tfiles = [f for f in files if f.endswith("_transcript.txt")]
            mfiles = [f for f in files if f.endswith("_MOM.md")]
            if tfiles:
                transcript = open(os.path.join(MEETINGS_DIR, tfiles[-1]),
                                  encoding="utf-8").read()
            if mfiles:
                mom = open(os.path.join(MEETINGS_DIR, mfiles[-1]),
                           encoding="utf-8").read()
        if transcript.strip():
            set_state(status="done", message="Meeting ended. Minutes are ready.",
                      transcript=transcript, mom=mom)
        else:
            set_state(status="error",
                      message="Agent could not save a transcript. Common reasons: "
                              "host did not admit the agent, captions were off, "
                              "or Google login is not saved (run: python meet_bot.py --login).",
                      transcript="", mom=mom)
    except Exception as e:
        set_state(status="error", message=f"Agent failed to start: {e}")
    finally:
        with lock:
            # Only clear refs belonging to this run; a reset/new run may
            # already have replaced them.
            if agent_thread is threading.current_thread():
                agent_thread = None
                agent_started_at = None
            if proc is not None and proc.poll() is not None:
                proc = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_html_file(self, filename):
        # Only a plain .html basename is served, from repo root or web/.
        filename = os.path.basename(unquote(filename))
        if not filename.lower().endswith(".html"):
            self.send_json({"error": "not found"}, 404)
            return
        for root in STATIC_ROOTS:
            path = os.path.join(root, filename)
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
        self.send_json({"error": f"{filename} not found"}, 404)

    def do_GET(self):
        route = urlparse(self.path).path
        if route in ("/", "/index.html", "/dashboard.html"):
            self.send_html_file("index.html")
        elif route.lower().endswith(".html"):
            # login.html, admin.html and any other page beside index.html.
            self.send_html_file(route)
        elif route == "/api/status":
            current = refresh_state()
            current["agent_running"] = bool(
                agent_thread is not None and agent_thread.is_alive())
            self.send_json(current)
        elif route == "/api/meetings":
            items = []
            if os.path.isdir(MEETINGS_DIR):
                for f in sorted(os.listdir(MEETINGS_DIR), reverse=True):
                    if f.endswith("_MOM.md"):
                        items.append(f.replace("_MOM.md", ""))
            self.send_json({"meetings": items})
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        global proc, agent_thread, agent_started_at
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        route = urlparse(self.path).path
        if route == "/api/join":
            link = (data.get("link") or "").strip()
            if not re.search(r"meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}", link):
                self.send_json({"ok": False,
                                "message": "Please paste a valid Google Meet link, "
                                           "for example meet.google.com/abc-defg-hij"}, 400)
                return
            refresh_state()  # never block on a dead worker's stale state
            with lock:
                busy = state["status"] in ("joining", "live") and (
                    agent_thread is not None and agent_thread.is_alive())
                if not busy:
                    # Claim the slot before starting so status is truthful
                    # and a second click cannot race in.
                    agent_thread = threading.Thread(
                        target=run_agent, args=(link,), daemon=True)
                    agent_started_at = time.time()
                    state.update(status="joining",
                                 message="Agent is joining the meeting.",
                                 transcript="", mom="", link=link)
                    thread_to_start = agent_thread
                else:
                    thread_to_start = None
            if busy:
                self.send_json({"ok": False,
                                "message": "Agent is already in a meeting. "
                                           "Use Reset agent if it is stuck."}, 409)
                return
            thread_to_start.start()
            self.send_json({"ok": True, "message": "Agent is joining the meeting."})
        elif route == "/api/reset":
            current = reset_agent()
            self.send_json({"ok": True, "message": current["message"],
                            "status": current["status"]})
        elif route == "/api/stop":
            refresh_state()
            if proc and proc.poll() is None:
                proc.terminate()
                set_state(status="done", message="Meeting stopped. Minutes are being prepared.")
                self.send_json({"ok": True})
            else:
                self.send_json({"ok": False, "message": "No meeting is running."}, 409)
        else:
            self.send_json({"error": "not found"}, 404)


if __name__ == "__main__":
    print(f"MeetMinutes server chal raha hai: http://localhost:{PORT}")
    print("Browser me ye link kholo, Meet link daalo, agent meeting me jayega.")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
