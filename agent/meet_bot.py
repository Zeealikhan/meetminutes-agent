#!/usr/bin/env python3
"""
MeetMinutes Agent - joins a Google Meet, reads live captions, and saves a
transcript plus Minutes of Meeting (MOM) when the meeting ends.

Echo safety (important when the agent runs on the same PC as a participant):
the agent opens its own Chromium window, so without protection that window
would play the meeting audio through the PC speakers a second time, and a
live microphone in that window could pick the speakers up again. That is
the echo. This bot therefore launches Chromium with:
  --mute-audio                        agent window plays NO meeting audio
  --use-fake-device-for-media-stream  fake (silent) mic/camera, never the
                                      real microphone or webcam
  --use-fake-ui-for-media-stream      no permission prompts to click
  permissions=[]                      no mic/camera permission is granted
and it turns microphone and camera OFF and verifies they are off before
clicking Join, and again after entering the meeting.

Setup:
  pip install playwright
  playwright install chromium

First-time Google login (saved in the 'browser-profile' folder):
  python meet_bot.py --login

Send the agent to a meeting:
  python meet_bot.py https://meet.google.com/xxx-xxxx-xxx
Press Ctrl+C when the meeting ends; transcript and MOM are saved in
'meetings/'.

Environment:
  MEET_HEADLESS     Headless by default (no visible window). Set MEET_HEADLESS=0 only for debugging. Note: Google
                    Meet captions and guest joining are less reliable
                    headless; if captions stay empty, set MEET_HEADLESS=0
                    (headed) so you can see and admit the agent.
  MEET_JOIN_TIMEOUT_SEC   How long to wait in the lobby for admission
                          (default 300).

Note: tell all participants that MeetMinutes Agent is listening before it
joins. It joins under that name so everyone can see it.
"""
import argparse
import os
import re
import signal
import sys
import time
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(BASE_DIR, "browser-profile")
MEETINGS_DIR = os.path.join(BASE_DIR, "meetings")
AGENT_NAME = "MeetMinutes Agent"

# Chromium flags. The first four are the echo fix; keep them together.
LAUNCH_ARGS = [
    "--mute-audio",                          # agent window is silent
    "--use-fake-device-for-media-stream",    # fake mic/camera, not real ones
    "--use-fake-ui-for-media-stream",        # auto-dismiss media prompts
    "--autoplay-policy=no-user-gesture-required",
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--disable-dev-shm-usage",
]

# No microphone/camera (or any other) permission is granted to the page.
CONTEXT_PERMISSIONS = []

_stop_requested = False


def _request_stop(signum, frame):  # noqa: ARG001 - signal handler signature
    global _stop_requested
    _stop_requested = True
    print("\nStop requested. Saving transcript and preparing minutes...")


def headless_from_env(env=None):
    env = os.environ if env is None else env
    return str(env.get("MEET_HEADLESS", "1")).strip().lower() not in ("0", "false", "no", "off")


def launch_kwargs(headless=None):
    """Keyword arguments for launch_persistent_context (unit-testable)."""
    if headless is None:
        headless = headless_from_env()
    return {
        "headless": bool(headless),
        "args": list(LAUNCH_ARGS),
        "permissions": list(CONTEXT_PERMISSIONS),
    }


MEET_PATH_RE = re.compile(r"/([a-z]{3}-[a-z]{4}-[a-z]{3})/?$", re.IGNORECASE)


def canonical_meet_url(url):
    """Return the canonical Meet URL, or None for anything else.

    Only meet.google.com/xxx-xxxx-xxx is accepted (bare, http or https;
    the query string is kept because authuser selects the Google
    account). A substring check would let a link like
    https://evil.example/?x=meet.google.com/abc-defg-hij send the
    logged-in agent browser to an arbitrary site.
    """
    from urllib.parse import urlparse
    if not isinstance(url, str):
        return None
    url = url.strip()
    if url.lower().startswith("meet.google.com/"):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") \
            or parsed.hostname != "meet.google.com":
        return None
    m = MEET_PATH_RE.fullmatch(parsed.path or "")
    if not m:
        return None
    canonical = "https://meet.google.com/" + m.group(1).lower()
    return canonical + ("?" + parsed.query if parsed.query else "")


def _sync_playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run: pip install playwright && "
            "playwright install chromium"
        ) from exc
    return sync_playwright


def login():
    sync_playwright = _sync_playwright()
    with sync_playwright() as p:
        # Headed on purpose: the user must sign in by hand. Still muted with
        # fake devices so this window can never echo either.
        ctx = p.chromium.launch_persistent_context(
            PROFILE_DIR, **launch_kwargs(headless=False))
        page = ctx.new_page()
        page.goto("https://accounts.google.com/")
        print("Sign in to your Google account in the browser window.")
        input("Press Enter here after signing in...")
        ctx.close()
    print("Login saved. You can now send the agent to a meeting.")


# Reads Google Meet's caption DOM into window.__captions. Safe to inject
# repeatedly: it keeps existing captions and replaces its own timer.
CAPTION_HOOK = """
() => {
  window.__captions = window.__captions || [];
  if (window.__captionTimer) clearInterval(window.__captionTimer);
  // Track the last text seen per caption box: rescanning an unchanged box
  // must not duplicate it, but the same words spoken again later (a new
  // box, or changed text) are a real repeat and must be kept.
  const boxText = window.__captionBoxText || (window.__captionBoxText = new WeakMap());
  const push = (speaker, text) => {
    text = (text || '').trim();
    if (!text) return;
    const last = window.__captions[window.__captions.length - 1];
    if (last && last.speaker === speaker && text.startsWith(last.text)) {
      last.text = text; return;  // caption grew: update, do not duplicate
    }
    if (last && last.speaker === speaker && last.text === text) return;
    window.__captions.push({speaker: speaker || '', text, t: Date.now()});
  };
  const scan = () => {
    const boxes = document.querySelectorAll(
      '[jsname="tgaKEf"], .a4cQT, [aria-live="polite"] div, .iOzk7');
    boxes.forEach(box => {
      const raw = box.innerText || '';
      if (boxText.get(box) === raw) return;
      boxText.set(box, raw);
      const parts = raw.split('\\n').map(s => s.trim()).filter(Boolean);
      if (parts.length >= 2) push(parts[0], parts.slice(1).join(' '));
      else if (parts.length === 1) push('', parts[0]);
    });
  };
  window.__captionTimer = setInterval(scan, 800);
  scan();
  return true;
}
"""


def _first_visible(page, selectors, timeout_ms=1500):
    """Return the first visible locator matching any selector, else None."""
    for selector in selectors:
        try:
            loc = page.locator(selector).first
            if loc.is_visible(timeout=timeout_ms):
                return loc
        except Exception:
            continue
    return None


def _button(page, name_pattern, timeout_ms=1500):
    try:
        btn = page.get_by_role("button", name=re.compile(name_pattern, re.I)).first
        if btn.is_visible(timeout=timeout_ms):
            return btn
    except Exception:
        pass
    return None


def ensure_devices_off(page, stage):
    """
    Turn microphone and camera off and verify via aria-labels.

    In Google Meet the toggle button is labelled with the action it will
    perform: "Turn off microphone" means the mic is currently ON, and
    "Turn on microphone" means it is already OFF. If a device is found on
    and cannot be turned off, raise instead of joining - joining with a
    live mic on the same PC is exactly what causes echo.
    """
    for device in ("microphone", "camera"):
        verified_off = False
        found_on = False
        for _attempt in range(4):
            if _button(page, rf"turn on {device}", timeout_ms=800):
                verified_off = True
                break
            off_btn = _button(page, rf"turn off {device}", timeout_ms=800)
            if off_btn is None:
                break  # No toggle visible (blocked / not rendered yet).
            found_on = True
            try:
                off_btn.click(timeout=3000)
            except Exception:
                pass
            page.wait_for_timeout(600)
        if verified_off:
            print(f"{device.capitalize()} is OFF ({stage}, verified).")
        elif found_on:
            raise RuntimeError(
                f"Could not turn the {device} off ({stage}). "
                "Not joining, to avoid echo. Check the agent window and retry.")
        else:
            # No toggle found: permissions are denied and the device is a
            # fake one, so nothing real can be captured. Say so plainly.
            print(f"{device.capitalize()} toggle not visible ({stage}); "
                  "permission is denied and only a fake device exists, "
                  "so no real audio/video can be sent.")


def fill_name(page):
    for _attempt in range(3):
        name_input = _first_visible(page, [
            'input[placeholder*="name" i]',
            'input[aria-label*="name" i]',
            'input[type="text"]',
        ], timeout_ms=2000)
        if name_input is None:
            return
        try:
            name_input.fill(AGENT_NAME)
            print(f"Name set to '{AGENT_NAME}'.")
            return
        except Exception:
            page.wait_for_timeout(1000)


def click_join(page):
    """Try the join buttons with retries. Returns True if one was clicked."""
    for _attempt in range(6):
        if _button(page, r"leave (call|meeting)", timeout_ms=500):
            return True  # Already inside.
        for label in (r"^join now$", r"^ask to join$", r"^join$", r"join now", r"ask to join"):
            btn = _button(page, label, timeout_ms=1200)
            if btn is not None:
                try:
                    btn.click(timeout=3000)
                    print("Clicked Join. If the host must approve, please "
                          f"admit '{AGENT_NAME}' in Google Meet.")
                    return True
                except Exception:
                    continue
        page.wait_for_timeout(2000)
    return False


def wait_until_in_meeting(page, timeout_sec):
    """
    Wait through the lobby until admitted. In-meeting is detected by the
    Leave button (captions button as a secondary signal). Returns True if
    inside, False on denial/timeout/stop.
    """
    deadline = time.time() + timeout_sec
    last_notice = 0.0
    while time.time() < deadline and not _stop_requested:
        if _button(page, r"leave (call|meeting)", timeout_ms=800):
            print("Agent is in the meeting.")
            return True
        try:
            body = page.inner_text("body", timeout=3000)[:3000].lower()
        except Exception:
            body = ""
        if any(s in body for s in ("you can't join", "you cannot join",
                                   "denied your request", "request was denied",
                                   "meeting has ended", "you left the meeting")):
            print("The agent could not enter the meeting (denied, ended, or "
                  "not allowed). Check that the host admits "
                  f"'{AGENT_NAME}' and that the link is correct.")
            return False
        if time.time() - last_notice >= 15:
            last_notice = time.time()
            if "asking to join" in body or "waiting" in body:
                print("Waiting to be admitted by the host...")
            else:
                print("Waiting to enter the meeting...")
        page.wait_for_timeout(2000)
    if _stop_requested:
        print("Stopped while waiting to enter the meeting.")
    else:
        print(f"Timed out after {timeout_sec}s waiting to be admitted. "
              "The host may not have admitted the agent.")
    return False


def turn_captions_on(page):
    """Turn captions on with retries; verify via the toggle's aria-label."""
    for _attempt in range(6):
        if _button(page, r"turn off captions", timeout_ms=800):
            print("Captions are ON (verified).")
            return True
        btn = _button(page, r"turn on captions|captions", timeout_ms=1200)
        if btn is not None:
            try:
                btn.click(timeout=3000)
            except Exception:
                pass
            page.wait_for_timeout(1200)
            continue
        page.wait_for_timeout(2000)
    print("Warning: could not confirm captions are ON. The transcript may "
          "stay empty. In the agent window, click the CC (captions) button.")
    return False


def inject_caption_hook(page):
    try:
        page.evaluate(CAPTION_HOOK)
        return True
    except Exception:
        return False


def _merge_captions(collected, fresh):
    """Merge a caption snapshot into the collected lines, in place.

    Each poll returns the browser hook's full append-only list, whose last
    line may have grown since the previous poll. If the snapshot extends
    what we already have, it replaces it (so a partial line and its full
    version are never both kept, and re-merging the same snapshot is a
    no-op). If the page navigated and the hook restarted with a new list,
    its lines are appended, skipping any overlap with our tail. Legitimate
    repeats ("Yes." said again later) are preserved.
    """
    fresh = [{"speaker": c.get("speaker", ""),
              "text": (c.get("text", "") or "").strip()}
             for c in fresh or []]
    fresh = [c for c in fresh if c["text"]]
    if not fresh:
        return
    if not collected:
        collected.extend(fresh)
        return
    overlap = min(len(collected), len(fresh))
    extends = all(
        collected[i]["speaker"] == fresh[i]["speaker"] and
        (fresh[i]["text"] == collected[i]["text"] or
         fresh[i]["text"].startswith(collected[i]["text"]))
        for i in range(overlap))
    if extends and len(fresh) >= len(collected):
        collected[:] = fresh
        return
    if extends:
        # Shorter snapshot of the same list: only the last line may grow.
        if fresh[-1]["text"].startswith(collected[len(fresh) - 1]["text"]):
            collected[len(fresh) - 1] = fresh[-1]
        return
    # Hook restarted (navigation): append, skipping tail overlap.
    for k in range(min(len(collected), len(fresh)), 0, -1):
        if collected[-k:] == fresh[:k]:
            collected.extend(fresh[k:])
            return
    collected.extend(fresh)

def build_mom_markdown(transcript, title, date_str=""):
    """
    Generate MOM markdown. The real implementation is agent.make_mom()
    (returns a MinutesOfMeeting) + agent.mom_to_markdown(); there is no
    'mom' module. Any failure falls back to a plain, honest document so
    the transcript is never lost.
    """
    if not transcript.strip():
        return (f"# Minutes of Meeting - {title}\n\n"
                "No captions were captured, so minutes could not be "
                "generated. Check that the agent was admitted and that "
                "captions were turned on.\n")
    try:
        try:
            from agent import make_mom, mom_to_markdown
        except ImportError as agent_exc:
            try:
                from mom import make_mom, mom_to_markdown  # legacy layout
            except ImportError:
                raise RuntimeError(
                    f"could not import the MOM generator from agent.py "
                    f"({agent_exc}). Install the requirements: "
                    "pip install -r requirements.txt") from agent_exc
        mom = make_mom(transcript, title=title)
        if isinstance(mom, str):
            return mom
        return mom_to_markdown(mom, date_str=date_str)
    except Exception as exc:
        print(f"Warning: MOM generation failed ({exc}). "
              "Saving the transcript with a fallback minutes file.")
        return (f"# Minutes of Meeting - {title}\n\n"
                f"Automatic minutes could not be generated: {exc}\n\n"
                "The full transcript is saved next to this file and can be "
                "used to generate minutes later.\n")


def join_meeting(url, headless=None):
    global _stop_requested
    _stop_requested = False
    url = canonical_meet_url(url)
    if url is None:
        raise ValueError(
            "Not a valid Google Meet link. Expected "
            "https://meet.google.com/xxx-xxxx-xxx")
    os.makedirs(MEETINGS_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    if headless is None:
        headless = headless_from_env()
    try:
        join_timeout = max(1, int(os.environ.get(
            "MEET_JOIN_TIMEOUT_SEC", "300")))
    except ValueError:
        join_timeout = 300

    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                signal.signal(sig, _request_stop)
            except (ValueError, OSError):
                pass  # Not the main thread; Ctrl+C handling still applies.

    sync_playwright = _sync_playwright()
    captions = []
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE_DIR,
                                                   **launch_kwargs(headless))
        try:
            page = ctx.new_page()
            print(f"Opening meeting: {url}")
            print("Agent window is muted and uses a fake microphone/camera, "
                  "so it cannot echo.")
            if headless:
                print("Headless mode is ON (default, no window opens). Note: captions "
                      "and guest joining may need headed mode; if the "
                      "transcript stays empty, set MEET_HEADLESS=0 for a visible debug window.")
            last_error = None
            for attempt in range(3):
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    last_error = None
                    break
                except Exception as exc:  # network hiccup: retry the load
                    last_error = exc
                    print(f"Page load attempt {attempt + 1} failed, retrying...")
                    page.wait_for_timeout(3000)
            if last_error is not None:
                raise RuntimeError(f"Could not open the meeting page: {last_error}")
            page.wait_for_timeout(4000)

            fill_name(page)
            ensure_devices_off(page, stage="before joining")

            if not click_join(page):
                print("Join button not found. The agent may need a saved "
                      "Google login: run 'python meet_bot.py --login' first.")
                return None, None

            if not wait_until_in_meeting(page, join_timeout):
                return None, None

            # Controls change after joining; verify mic/camera again inside.
            ensure_devices_off(page, stage="inside the meeting")
            turn_captions_on(page)
            inject_caption_hook(page)
            print("Agent is in the meeting and listening. "
                  "Captions are being saved as transcript.")
            print("Press Ctrl+C (or Stop in the dashboard) when the meeting "
                  "ends; transcript and minutes will be saved.")

            last_count = -1
            while not _stop_requested:
                page.wait_for_timeout(3000)
                try:
                    fresh = page.evaluate("() => window.__captions || null")
                except Exception:
                    fresh = None
                if fresh is None:
                    # Page navigated/reloaded and the hook is gone.
                    if inject_caption_hook(page):
                        print("Caption reader re-attached.")
                    continue
                _merge_captions(captions, fresh)
                if len(captions) != last_count:
                    last_count = len(captions)
                    print(f"Caption lines saved so far: {last_count}")
                try:
                    body = page.inner_text("body", timeout=3000)[:2000].lower()
                except Exception:
                    body = ""
                if ("you left the meeting" in body
                        or "return to home screen" in body
                        or "meeting has ended" in body):
                    print("Meeting has ended.")
                    break
                if not _button(page, r"leave (call|meeting)", timeout_ms=500):
                    # Possibly removed or dropped; give it one re-check.
                    page.wait_for_timeout(3000)
                    if not _button(page, r"leave (call|meeting)", timeout_ms=500):
                        print("Agent is no longer in the meeting.")
                        break
            # Final drain before closing.
            try:
                _merge_captions(captions,
                                page.evaluate("() => window.__captions || []"))
            except Exception:
                pass
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    try:
        from romanize import romanize
    except ImportError:
        def romanize(text):
            return text
    lines = []
    for c in captions:
        who = c.get("speaker") or "Speaker"
        lines.append(f"{who}: {romanize(c['text'])}")  # Hindi/Urdu -> Roman
    transcript = "\n".join(lines)
    tpath = os.path.join(MEETINGS_DIR, f"{stamp}_transcript.txt")
    with open(tpath, "w", encoding="utf-8") as f:
        f.write(transcript)
    print(f"Transcript saved: {tpath} ({len(lines)} lines)")

    print("Preparing minutes of meeting...")
    mom = build_mom_markdown(transcript, title=f"Google Meet {stamp}",
                             date_str=datetime.now().strftime("%d %B %Y"))
    mpath = os.path.join(MEETINGS_DIR, f"{stamp}_MOM.md")
    with open(mpath, "w", encoding="utf-8") as f:
        f.write(mom)
    print(f"Minutes saved: {mpath}")
    print(mom)
    return tpath, mpath


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="MeetMinutes Agent - Google Meet bot")
    ap.add_argument("url", nargs="?", help="Google Meet link")
    ap.add_argument("--login", action="store_true",
                    help="Save a Google login for the agent (first time only)")
    ap.add_argument("--headless", action="store_true",
                    help="Run Chromium headless (same as MEET_HEADLESS=1); "
                         "captions may need headed mode")
    args = ap.parse_args()
    if args.login:
        login()
    elif args.url:
        join_meeting(args.url, headless=True if args.headless else None)
    else:
        ap.print_help()
        sys.exit(1)
