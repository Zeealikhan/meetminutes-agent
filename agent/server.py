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
run_id = 0  # generation counter: a reset/new run invalidates older workers
MAX_BODY_BYTES = 2_000_000
MEET_LINK_RE = re.compile(
    r"^(?:https?://)?meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})/?"
    r"(?:\?([^\s#]*))?(?:#[^\s]*)?$", re.IGNORECASE)


def canonical_meet_link(link):
    """Canonical Meet URL or None. Anchored: a substring match would let
    https://evil.example/?x=meet.google.com/abc-defg-hij through and send
    the logged-in agent browser to an arbitrary site. The query string is
    kept (authuser selects the Google account); the code is lowercased."""
    if not isinstance(link, str):
        return None
    m = MEET_LINK_RE.match(link.strip())
    if not m:
        return None
    url = "https://meet.google.com/" + m.group(1).lower()
    return url + ("?" + m.group(2) if m.group(2) else "")


def _as_bool(value):
    """Strict checkbox parsing ('false' must not mean True); None=invalid."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no", ""):
            return False
    return None


def _clean_title(data):
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        return "Meeting"
    return re.sub(r"\s+", " ", title).strip()[:120]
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


def set_state_if_current(my_run, **kw):
    """Update state only if this worker is still the current run, so a
    reset or a newer meeting is never overwritten by an older worker
    finishing late (which also emailed the old PDFs for a new request)."""
    with lock:
        if run_id != my_run:
            return False
        state.update(kw)
        return True


def refresh_state():
    """Clear a stale joining/live state when its worker thread has died."""
    global proc, agent_thread, agent_started_at, run_id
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
        run_id += 1
        state.update(
            status="idle",
            message="Agent is ready. Paste a Meet link to send it to a meeting.",
            link="",
        )
        return dict(state)


def reset_agent():
    """Force-reset stuck agent state, stopping its process if one remains.

    Bumping run_id makes the old worker a no-op when it finishes, so it
    cannot overwrite a newer meeting or email its PDFs against a newer
    request. The old worker is joined briefly so a new agent does not
    fight the dying one for the same browser profile.
    """
    global proc, agent_thread, agent_started_at, run_id
    with lock:
        running_proc = proc
        old_thread = agent_thread
        proc = None
        agent_thread = None
        agent_started_at = None
        run_id += 1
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
                running_proc.wait(timeout=5)
            except Exception:
                pass
    if old_thread is not None and old_thread is not threading.current_thread():
        old_thread.join(timeout=5)
        if old_thread.is_alive():
            # Still finishing (e.g. writing files): keep it registered so
            # /api/join reports busy instead of starting a second agent
            # on the same browser profile.
            with lock:
                if agent_thread is None:
                    agent_thread = old_thread
    return refresh_state()



def _pdf_choice(data):
    """Read email + checkbox choices; return (email, want_mom, want_tr, error)."""
    raw_email = data.get("email")
    email = raw_email.strip() if isinstance(raw_email, str) else ""
    want_mom = _as_bool(data.get("wantMom", data.get("want_mom", False)))
    want_tr = _as_bool(data.get("wantTranscript",
                                 data.get("want_transcript", False)))
    if want_mom is None or want_tr is None:
        return email, False, False, ("Please select at least one PDF: "
                                     "Minutes of Meeting, Meeting "
                                     "transcript, or both.")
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


def deliver_pdf_request(mom, transcript, my_run=None):
    """Send the saved start-of-meeting request now that the meeting ended."""
    with lock:
        if my_run is not None and run_id != my_run:
            return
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
        if my_run is None:
            set_state(pdf_request=req)
        else:
            set_state_if_current(my_run, pdf_request=req)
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
    # Do not clobber a request saved for a newer meeting while sending.
    if my_run is None:
        set_state(pdf_request=req)
    else:
        set_state_if_current(my_run, pdf_request=req)


def run_agent(link, my_run=None):
    global proc, agent_thread, agent_started_at
    if my_run is None:
        with lock:
            my_run = run_id
    started_at = time.time()
    new_proc = None
    # pdf_request is cleared when the join slot is claimed, not here, so a
    # request saved right after clicking Join is never wiped by this thread.
    set_state_if_current(
        my_run, status="joining",
        message="Opening the meeting link. The agent has not reached "
                "the lobby yet.",
        transcript="", mom="", link=link, log=[])
    try:
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"  # status lines arrive immediately
        # MEET_HEADLESS / MEET_JOIN_TIMEOUT_SEC pass through unchanged.
        popen_kwargs = {}
        if sys.platform == "win32":
            # Without its own process group, send_signal(SIGINT) on Windows
            # cannot deliver Ctrl+C to the bot alone, so Stop would have to
            # terminate it and the transcript would not be saved.
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        new_proc = subprocess.Popen(
            [sys.executable, os.path.join(BASE, "meet_bot.py"), link],
            cwd=BASE, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", **popen_kwargs)
        with lock:
            if run_id == my_run:
                proc = new_proc
            else:
                # Reset/stop landed while the bot was starting and could
                # not see this process; do not leave it running orphaned.
                try:
                    new_proc.terminate()
                except Exception:
                    pass
        for line in new_proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            with lock:
                if run_id == my_run:
                    state["log"] = (state.get("log") or [])[-19:] + [line]
            low = line.lower()
            if "agent is in the lobby" in low or "waiting to be admitted" in low:
                set_state_if_current(my_run, status="joining",
                          message="Agent is in the lobby. Please admit "
                                  "\u201cMeetMinutes Agent\u201d in Google Meet.")
            elif "sign-in required" in low:
                set_state_if_current(my_run, status="joining",
                          message="Google Meet is asking the agent to sign in. "
                                  "Run the one-time login, then send the agent again.")
            elif "retrying with an invisible" in low:
                set_state_if_current(my_run, status="joining",
                          message="The first join attempt did not reach the lobby. "
                                  "Retrying automatically\u2026")
            elif "join button clicked" in low:
                set_state_if_current(my_run, status="joining",
                          message="Join requested. Confirming the agent reached "
                                  "the lobby\u2026")
            elif "opening meeting" in low:
                set_state_if_current(my_run, status="joining",
                          message="Opening the meeting link\u2026")
            elif "agent is in the meeting and listening" in low:
                set_state_if_current(my_run, status="live",
                          message="Agent is in the meeting and listening. "
                                  "Captions are being saved as transcript.")
            elif "could not confirm captions" in low:
                set_state_if_current(my_run, message="Agent is in the meeting, but captions "
                                  "could not be confirmed. Click CC in the "
                                  "agent window if the transcript stays empty.")
        new_proc.wait()
        # Read the newest transcript and minutes files.
        transcript = mom = ""
        if os.path.isdir(MEETINGS_DIR):
            # Only files from this run; never present an old meeting's
            # transcript as this meeting's result.
            files = sorted(
                (f for f in os.listdir(MEETINGS_DIR)
                 if os.path.getmtime(os.path.join(MEETINGS_DIR, f))
                 >= started_at - 2),
                key=lambda f: os.path.getmtime(os.path.join(MEETINGS_DIR, f)))
            tfiles = [f for f in files if f.endswith("_transcript.txt")]
            mfiles = [f for f in files if f.endswith("_MOM.md")]
            if tfiles:
                transcript = open(os.path.join(MEETINGS_DIR, tfiles[-1]),
                                  encoding="utf-8").read()
            if mfiles:
                mom = open(os.path.join(MEETINGS_DIR, mfiles[-1]),
                           encoding="utf-8").read()
        if transcript.strip():
            if set_state_if_current(
                    my_run, status="done",
                    message="Meeting ended. Minutes are ready.",
                    transcript=transcript, mom=mom):
                deliver_pdf_request(mom, transcript, my_run=my_run)
        else:
            set_state_if_current(my_run, status="error",
                      message="Agent could not save a transcript. Common reasons: "
                              "host did not admit the agent, captions were off, "
                              "or Google login is not saved (run: python meet_bot.py --login).",
                      transcript="", mom=mom)
    except Exception as e:
        set_state_if_current(my_run, status="error",
                             message=f"Agent failed to start: {e}")
    finally:
        with lock:
            # Only clear refs belonging to this run; a reset/new run may
            # already have replaced them.
            if agent_thread is threading.current_thread():
                agent_thread = None
                agent_started_at = None
            if proc is new_proc and proc is not None and proc.poll() is not None:
                proc = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _request_allowed(self):
        """Block cross-site requests to this localhost-only API.

        The server has no login (single-user, loopback only), so without
        this any website the user visits could POST to 127.0.0.1:8765 with
        a simple text/plain request (no CORS preflight) and make the agent
        join a meeting, stop/reset it, or email PDFs through the owner's
        Resend account. Browsers always send Origin on POST; only this
        server's own origin is allowed. The Host check also stops DNS
        rebinding. Non-browser local clients send no Origin and still work.
        """
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT,
                        "127.0.0.1", "localhost"):
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in ("http://127.0.0.1:%d" % PORT,
                                      "http://localhost:%d" % PORT):
            return False
        return True

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if getattr(self, "_head_only", False):
            return
        self.wfile.write(body)

    def send_html_file(self, filename):
        # Only a plain .html basename is served, from repo root or web/.
        # Lookup is case-insensitive so /LOGIN.HTML works on Linux too.
        filename = os.path.basename(unquote(filename))
        if not filename.lower().endswith(".html"):
            self.send_json({"error": "not found"}, 404)
            return
        for root in STATIC_ROOTS:
            path = None
            try:
                for entry in os.listdir(root):
                    if entry.lower() == filename.lower():
                        path = os.path.join(root, entry)
                        break
            except OSError:
                continue
            if path and os.path.isfile(path):
                with open(path, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if not getattr(self, "_head_only", False):
                    self.wfile.write(body)
                return
        self.send_json({"error": f"{filename} not found"}, 404)

    def do_GET(self):
        if not self._request_allowed():
            self.send_json({"error": "forbidden"}, 403)
            return
        route = urlparse(self.path).path
        if route in ("/", "/index.html", "/dashboard.html"):
            self.send_html_file("index.html")
        elif re.fullmatch(r"/[A-Za-z0-9._-]+\.html", route, re.IGNORECASE):
            # login.html, admin.html and any other page beside index.html.
            # Single segment only: /web/index.html and /../web/login.html
            # are not routes, even though the basename exists.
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

    def do_HEAD(self):
        self._head_only = True
        self.do_GET()

    def _method_not_allowed(self):
        if not self._request_allowed():
            self.send_json({"error": "forbidden"}, 403)
            return
        self.send_json({"error": "method not allowed"}, 405)

    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_OPTIONS = _method_not_allowed

    def do_POST(self):
        global proc, agent_thread, agent_started_at, run_id
        if not self._request_allowed():
            self.send_json({"ok": False, "message": "Forbidden."}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.send_json({"ok": False,
                            "message": "Invalid Content-Length."}, 400)
            return
        if length < 0:
            self.send_json({"ok": False,
                            "message": "Invalid Content-Length."}, 400)
            return
        if length > MAX_BODY_BYTES:
            self.send_json({"ok": False, "message": "Request too large."}, 413)
            return
        # A non-empty body must be JSON. This also defeats simple-request
        # CSRF (text/plain form posts) even before the Origin check.
        content_type = (self.headers.get("Content-Type") or "").lower()
        if length and not content_type.startswith("application/json"):
            self.send_json({"ok": False,
                            "message": "Content-Type must be "
                                       "application/json."}, 415)
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            self.send_json({"ok": False,
                            "message": "Request body must be valid JSON."},
                           400)
            return
        if not isinstance(data, dict):
            self.send_json({"ok": False,
                            "message": "Request body must be a JSON "
                                       "object."}, 400)
            return
        route = urlparse(self.path).path
        if route == "/api/join":
            link = canonical_meet_link(data.get("link"))
            if not link:
                self.send_json({"ok": False,
                                "message": "Please paste a valid Google Meet link, "
                                           "for example meet.google.com/abc-defg-hij"}, 400)
                return
            refresh_state()  # never block on a dead worker's stale state
            with lock:
                busy = agent_thread is not None and agent_thread.is_alive()
                if not busy:
                    # Claim the slot before starting so status is truthful
                    # and a second click cannot race in. Clearing the PDF
                    # request here (not in the worker) closes the race
                    # where a request saved just after Join was wiped.
                    run_id += 1
                    my_run = run_id
                    agent_thread = threading.Thread(
                        target=run_agent, args=(link, my_run), daemon=True)
                    agent_started_at = time.time()
                    state.update(status="joining",
                                 message="Agent is joining the meeting.",
                                 transcript="", mom="", link=link, log=[],
                                 pdf_request=None)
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
                   "title": _clean_title(data),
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
            if ("momText" in data and data["momText"] is not None
                    and not isinstance(data["momText"], str)) or (
                    "transcriptText" in data
                    and data["transcriptText"] is not None
                    and not isinstance(data["transcriptText"], str)):
                self.send_json({"ok": False, "message":
                                "Minutes and transcript text must be "
                                "strings."}, 400)
                return
            if "momText" in data or "transcriptText" in data:
                # Demo / saved meetings live in the browser; use the pair
                # the caller sent as a pair, never mix a demo transcript
                # with a real meeting's minutes (or vice versa).
                mom = (data.get("momText") or "")[:200000]
                transcript = (data.get("transcriptText") or "")[:200000]
            else:
                with lock:
                    mom = state.get("mom") or ""
                    transcript = state.get("transcript") or ""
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
                    email, _clean_title(data),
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
            with lock:
                starting = (proc is None and agent_thread is not None
                            and agent_thread.is_alive()
                            and state["status"] in ("joining", "live"))
                if starting:
                    # Bot process not registered yet: invalidate the run;
                    # run_agent terminates the process as soon as it starts.
                    run_id += 1
                    state.update(
                        status="idle",
                        message="Agent stopped before joining. Paste a "
                                "Meet link to send it to a meeting.",
                        link="")
            if starting:
                self.send_json({"ok": True,
                                "message": "Stopping the agent before it "
                                           "joins the meeting."})
            elif proc and proc.poll() is None:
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
                timer = threading.Timer(90, force_stop)  # allow MOM generation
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
