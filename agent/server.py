#!/usr/bin/env python3
"""
MeetMinutes Agent - local server.

Connects the dashboard page to the real agent:
- Paste a Meet link on the page; this server runs meet_bot.py, which joins
  the meeting as "MeetMinutes Agent" with a muted window and fake
  microphone/camera, so it cannot echo on the same PC.
- After the meeting, the transcript and minutes are served back to the page.

Run:
  python server.py
Then open http://localhost:8765

First time only, save a Google login for the agent:
  python meet_bot.py --login

Environment:
  MEET_HEADLESS=1   Run the agent browser headless (captions may need the
                    default headed mode). Passed through to meet_bot.py.
  MEETMINUTES_PORT  Port to listen on (default 8765).
"""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import unquote, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
MEETINGS_DIR = os.path.join(BASE, "meetings")
PORT = int(os.environ.get("MEETMINUTES_PORT", "8765"))

state = {"status": "idle", "message": "Waiting for a meeting link.",
         "transcript": "", "mom": "", "link": "", "log": [],
         "pdf_request": None}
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
            transcript="", mom="", link="", log=[], pdf_request=None,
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



def _pdf_choice(data):
    """Read email + checkbox choices; return (email, want_mom, want_tr, error)."""
    email = str(data.get("email") or "").strip()
    want_mom = bool(data.get("wantMom", data.get("want_mom", False)))
    want_tr = bool(data.get("wantTranscript",
                            data.get("want_transcript", False)))
    try:
        import mailer
        ok = mailer.valid_email(email)
    except Exception:
        ok = bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$", email))
    if not ok:
        return email, want_mom, want_tr, "Please enter a valid email address."
    if not want_mom and not want_tr:
        return (email, want_mom, want_tr,
                "Please select at least one PDF: Minutes of Meeting, "
                "Meeting transcript, or both.")
    return email, want_mom, want_tr, None


def _choice_label(want_mom, want_tr):
    parts = []
    if want_mom:
        parts.append("Minutes of Meeting (PDF)")
    if want_tr:
        parts.append("Meeting transcript (PDF)")
    return " and ".join(parts)


def deliver_pdf_request(mom, transcript):
    """Send the saved start-of-meeting request now that the meeting ended."""
    with lock:
        req = dict(state.get("pdf_request") or {})
    if not req or req.get("status") != "waiting":
        return
    want_mom = bool(req.get("wantMom")) and bool((mom or "").strip())
    want_tr = bool(req.get("wantTranscript")) and bool((transcript or "").strip())
    missing = []
    if req.get("wantMom") and not want_mom:
        missing.append("Minutes of Meeting")
    if req.get("wantTranscript") and not want_tr:
        missing.append("Meeting transcript")
    if not want_mom and not want_tr:
        req.update(status="error",
                   message="Your PDFs could not be emailed because the "
                           "meeting produced no transcript or minutes.")
        set_state(pdf_request=req)
        return
    try:
        import mailer
        result = mailer.send_selected_pdfs(
            req["email"], req.get("title") or "Meeting",
            mom_text=mom, transcript_text=transcript,
            want_mom=want_mom, want_transcript=want_tr)
        msg = "Sent %s to %s." % (_choice_label(want_mom, want_tr),
                                  req["email"])
        if missing:
            msg += " (%s was not available.)" % " and ".join(missing)
        if result.get("warning"):
            msg += " " + result["warning"]
        req.update(status="sent", message=msg)
    except Exception as e:
        req.update(status="error",
                   message="Your PDFs could not be emailed: %s" % e)
    set_state(pdf_request=req)


def run_agent(link):
    global proc, agent_thread, agent_started_at
    started_at = time.time()
    set_state(status="joining",
              message="Agent is joining the meeting. If the host must approve, "
                      "please admit “MeetMinutes Agent” in Google Meet.",
              transcript="", mom="", link=link, log=[], pdf_request=None)
    try:
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"  # status lines arrive immediately
        # MEET_HEADLESS / MEET_JOIN_TIMEOUT_SEC pass through unchanged.
        proc = subprocess.Popen(
            [sys.executable, os.path.join(BASE, "meet_bot.py"), link],
            cwd=BASE, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace")
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            with lock:
                state["log"] = (state.get("log") or [])[-19:] + [line]
            low = line.lower()
            if "agent is in the meeting and listening" in low:
                set_state(status="live",
                          message="Agent is in the meeting and listening. "
                                  "Captions are being saved as transcript.")
            elif "waiting to be admitted" in low:
                set_state(status="joining",
                          message="Agent is waiting to be admitted. Please "
                                  "admit \u201cMeetMinutes Agent\u201d in Google Meet.")
            elif "could not confirm captions" in low:
                set_state(message="Agent is in the meeting, but captions "
                                  "could not be confirmed. Click CC in the "
                                  "agent window if the transcript stays empty.")
        proc.wait()
        # Read the newest transcript and minutes files.
        transcript = mom = ""
        if os.path.isdir(MEETINGS_DIR):
            # Only files from this run; never present an old meeting's
            # transcript as this meeting's result.
            files = sorted(
                f for f in os.listdir(MEETINGS_DIR)
                if os.path.getmtime(os.path.join(MEETINGS_DIR, f)) >= started_at - 2)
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
            deliver_pdf_request(mom, transcript)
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
        elif route == "/api/pdf-request":
            # Saved at the START of the meeting (card shown on join);
            # PDFs are emailed automatically when the meeting ends.
            # Posting again before the end edits the saved request.
            email, want_mom, want_tr, error = _pdf_choice(data)
            if error:
                self.send_json({"ok": False, "message": error}, 400)
                return
            with lock:
                current_status = state["status"]
                already_sent = ((state.get("pdf_request") or {})
                                .get("status") == "sent")
            if current_status == "done" or already_sent:
                self.send_json({"ok": False, "message":
                                "This meeting has already ended. Use "
                                "\u201cSend PDFs now\u201d to email them."}, 409)
                return
            req = {"email": email, "wantMom": want_mom,
                   "wantTranscript": want_tr,
                   "title": str(data.get("title") or "Meeting")[:120],
                   "status": "waiting",
                   "message": "Saved. %s will be emailed to %s when the "
                              "meeting ends. You can change this before "
                              "the meeting ends."
                              % (_choice_label(want_mom, want_tr), email)}
            set_state(pdf_request=req)
            self.send_json({"ok": True, "message": req["message"],
                            "pdf_request": req})
        elif route == "/api/send-pdfs":
            # Immediate send (after the meeting, or manual resend).
            email, want_mom, want_tr, error = _pdf_choice(data)
            if error:
                self.send_json({"ok": False, "message": error}, 400)
                return
            with lock:
                mom = state.get("mom") or ""
                transcript = state.get("transcript") or ""
            # Demo / saved meetings live in the browser; accept their text.
            mom = mom or str(data.get("momText") or "")[:200000]
            transcript = transcript or str(
                data.get("transcriptText") or "")[:200000]
            if want_mom and not mom.strip():
                self.send_json({"ok": False, "message":
                                "The Minutes of Meeting are not ready yet. "
                                "They are prepared when the meeting ends."},
                               409)
                return
            if want_tr and not transcript.strip():
                self.send_json({"ok": False, "message":
                                "The transcript is not ready yet. It is "
                                "saved when the meeting ends."}, 409)
                return
            try:
                import mailer
                result = mailer.send_selected_pdfs(
                    email, str(data.get("title") or "Meeting")[:120],
                    mom_text=mom, transcript_text=transcript,
                    want_mom=want_mom, want_transcript=want_tr)
            except Exception as e:
                self.send_json({"ok": False, "message": str(e)},
                               getattr(e, "status", 502))
                return
            message = "Sent %s to %s." % (
                _choice_label(want_mom, want_tr), email)
            if result.get("warning"):
                message += " " + result["warning"]
            with lock:
                req = dict(state.get("pdf_request") or {})
            if req:
                req.update(status="sent", message=message)
                set_state(pdf_request=req)
            self.send_json({"ok": True, "message": message,
                            "sent": result.get("sent"),
                            "warning": result.get("warning")})
        elif route == "/api/reset":
            current = reset_agent()
            self.send_json({"ok": True, "message": current["message"],
                            "status": current["status"]})
        elif route == "/api/stop":
            refresh_state()
            if proc and proc.poll() is None:
                running = proc
                # SIGINT lets meet_bot.py save the transcript and minutes
                # before exiting; force-stop only if it does not finish.
                try:
                    running.send_signal(signal.SIGINT)
                except Exception:
                    running.terminate()
                def force_stop():
                    if running.poll() is None:
                        try:
                            running.terminate()
                        except Exception:
                            pass
                timer = threading.Timer(30, force_stop)
                timer.daemon = True
                timer.start()
                set_state(message="Stopping the agent. Transcript and "
                                  "minutes are being prepared.")
                self.send_json({"ok": True,
                                "message": "Stopping the agent. Transcript "
                                           "and minutes are being prepared."})
            else:
                self.send_json({"ok": False, "message": "No meeting is running."}, 409)
        else:
            self.send_json({"error": "not found"}, 404)


if __name__ == "__main__":
    print(f"MeetMinutes server is running: http://localhost:{PORT}", flush=True)
    print("Open that link, paste a Google Meet link, and the agent will join "
          "with a muted window (no echo).")
    if os.environ.get("MEET_HEADLESS", "1").strip().lower() not in ("0", "false", "no", "off"):
        print("Headless mode is ON (default, no window opens). Captions may need "
              "headed mode; unset it if the transcript stays empty.")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
