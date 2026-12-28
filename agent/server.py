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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
MEETINGS_DIR = os.path.join(BASE, "meetings")
PORT = 8765

state = {"status": "idle", "message": "Waiting for a meeting link.",
         "transcript": "", "mom": "", "link": ""}
proc = None
lock = threading.Lock()


def set_state(**kw):
    with lock:
        state.update(kw)


def run_agent(link):
    global proc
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

    def do_GET(self):
        if self.path in ("/", "/index.html", "/dashboard.html"):
            path = os.path.join(BASE, "..", "index.html")
            if not os.path.exists(path):
                path = os.path.join(BASE, "..", "web", "index.html")
            if not os.path.exists(path):
                path = os.path.join(BASE, "dashboard.html")
            body = open(path, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/status":
            with lock:
                self.send_json(dict(state))
        elif self.path == "/api/meetings":
            items = []
            if os.path.isdir(MEETINGS_DIR):
                for f in sorted(os.listdir(MEETINGS_DIR), reverse=True):
                    if f.endswith("_MOM.md"):
                        items.append(f.replace("_MOM.md", ""))
            self.send_json({"meetings": items})
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        if self.path == "/api/join":
            link = (data.get("link") or "").strip()
            if not re.search(r"meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}", link):
                self.send_json({"ok": False,
                                "message": "Please paste a valid Google Meet link, "
                                           "for example meet.google.com/abc-defg-hij"}, 400)
                return
            with lock:
                busy = state["status"] in ("joining", "live")
            if busy:
                self.send_json({"ok": False,
                                "message": "Agent is already in a meeting."}, 409)
                return
            threading.Thread(target=run_agent, args=(link,), daemon=True).start()
            self.send_json({"ok": True, "message": "Agent is joining the meeting."})
        elif self.path == "/api/stop":
            global proc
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
