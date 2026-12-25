#!/usr/bin/env python3
"""
MeetMinutes Live — Google Meet me judne wala agent.

Kaam:
1. Diye gaye Google Meet link par ek participant ki tarah judta hai
   (naam: "MeetMinutes Agent" — sabko dikhta hai ke agent sun raha hai).
2. Meet ke live captions padh kar poori baatcheet transcript me save karta hai.
3. Meeting khatm hone par transcript file + MOM (Minutes of Meeting) bana deta hai.

Chalane se pehle:
  pip install playwright
  playwright install chromium

Pehli baar Google login:
  python meet_bot.py --login
  (browser khulega, apne Google account se login karo, phir Enter dabao.
   Login is folder ke 'browser-profile' me save rahega, dobara nahi mangega.)

Meeting me bhejna:
  python meet_bot.py https://meet.google.com/xxx-xxxx-xxx
  Meeting khatm ho to Ctrl+C dabao — transcript aur MOM 'meetings/' folder me milenge.

Note: Meeting record karne se pehle sab participants ko batao ke agent sun raha hai.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser-profile")
MEETINGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "meetings")
AGENT_NAME = "MeetMinutes Agent"


def login():
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE_DIR, headless=False)
        page = ctx.new_page()
        page.goto("https://accounts.google.com/")
        print("Browser me apne Google account se login karo.")
        input("Login ho jaye to yahan Enter dabao...")
        ctx.close()
    print("Login save ho gaya. Ab meeting me bhej sakte ho.")


# Meet captions DOM se padhne wala script: caption box ke naye text ko
# window.__captions array me jama karta hai.
CAPTION_HOOK = """
() => {
  window.__captions = window.__captions || [];
  const seen = new Set(window.__captions.map(c => c.text));
  const push = (speaker, text) => {
    text = (text || '').trim();
    if (!text) return;
    const last = window.__captions[window.__captions.length - 1];
    if (last && last.speaker === speaker && text.startsWith(last.text)) {
      last.text = text; return;
    }
    if (seen.has(text)) return;
    seen.add(text);
    window.__captions.push({speaker: speaker || '', text, t: Date.now()});
  };
  const scan = () => {
    // Google Meet caption containers (class names badalte rehte hain,
    // isliye kai selectors try karte hain)
    const boxes = document.querySelectorAll(
      '[jsname="tgaKEf"], .a4cQT, [aria-live="polite"] div, .iOzk7');
    boxes.forEach(box => {
      const parts = box.innerText.split('\\n').map(s => s.trim()).filter(Boolean);
      if (parts.length >= 2) push(parts[0], parts.slice(1).join(' '));
      else if (parts.length === 1) push('', parts[0]);
    });
  };
  window.__captionTimer = setInterval(scan, 800);
  return true;
}
"""


def join_meeting(url: str):
    os.makedirs(MEETINGS_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            PROFILE_DIR,
            headless=False,
            args=["--use-fake-ui-for-media-stream", "--disable-blink-features=AutomationControlled"],
        )
        page = ctx.new_page()
        print(f"Meeting khol raha hu: {url}")
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(4000)

        # Naam bharo (guest join par)
        try:
            name_input = page.locator('input[placeholder*="name" i], input[aria-label*="name" i]').first
            if name_input.is_visible(timeout=3000):
                name_input.fill(AGENT_NAME)
        except Exception:
            pass

        # Mic/camera band karo, phir Join dabao
        for label in ["Turn off microphone", "Turn off camera"]:
            try:
                btn = page.get_by_role("button", name=re.compile(label, re.I)).first
                if btn.is_visible(timeout=2000):
                    btn.click()
            except Exception:
                pass
        joined = False
        for label in ["Join now", "Ask to join", "Join"]:
            try:
                btn = page.get_by_role("button", name=re.compile(rf"^{label}$", re.I)).first
                if btn.is_visible(timeout=3000):
                    btn.click()
                    joined = True
                    print(f"'{label}' dabaa diya. Host approve kare to agent andar chala jayega.")
                    break
            except Exception:
                continue
        if not joined:
            print("Join button nahi mila — browser me khud dekh lo, shayad login chahiye.")
            print("Pehle chalao: python meet_bot.py --login")

        page.wait_for_timeout(6000)

        # Captions ON karo
        try:
            cc = page.get_by_role("button", name=re.compile(r"captions", re.I)).first
            if cc.is_visible(timeout=3000):
                cc.click()
                print("Captions ON kar diye.")
        except Exception:
            print("Captions button nahi mila — meeting me khud CC on kar dena,")
            print("warna transcript khaali rahega.")

        page.evaluate(CAPTION_HOOK)
        print("\nAgent meeting me hai aur sun raha hai.")
        print("Meeting khatm ho jaye to yahan Ctrl+C dabao — transcript aur MOM ban jayega.\n")

        captions = []
        try:
            while True:
                page.wait_for_timeout(5000)
                captions = page.evaluate("() => window.__captions || []")
                print(f"\rAb tak {len(captions)} caption lines save hui...", end="", flush=True)
                # Meeting khatm hone ki nishani: 'You left the meeting' / rejoin screen
                body = page.inner_text("body")[:2000].lower()
                if "you left the meeting" in body or "return to home screen" in body:
                    print("\nMeeting khatm ho gayi lagti hai.")
                    break
        except KeyboardInterrupt:
            print("\nRoka gaya. Transcript save kar raha hu...")
            try:
                captions = page.evaluate("() => window.__captions || []")
            except Exception:
                pass
        finally:
            ctx.close()

    # Transcript save karo
    from romanize import romanize
    lines = []
    for c in captions:
        c = dict(c); c["text"] = romanize(c["text"])  # Hindi/Urdu -> Roman Hinglish
        who = c.get("speaker") or "Speaker"
        lines.append(f"{who}: {c['text']}")
    transcript = "\n".join(lines)
    tpath = os.path.join(MEETINGS_DIR, f"{stamp}_transcript.txt")
    with open(tpath, "w", encoding="utf-8") as f:
        f.write(transcript)
    print(f"Transcript save: {tpath} ({len(lines)} lines)")

    # MOM banao
    from mom import make_mom
    mom = make_mom(transcript, title=f"Google Meet {stamp}")
    mpath = os.path.join(MEETINGS_DIR, f"{stamp}_MOM.md")
    with open(mpath, "w", encoding="utf-8") as f:
        f.write(mom)
    print(f"MOM save: {mpath}\n")
    print(mom)
    return tpath, mpath


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="MeetMinutes Live — Google Meet agent")
    ap.add_argument("url", nargs="?", help="Google Meet link")
    ap.add_argument("--login", action="store_true", help="Pehli baar Google login save karo")
    args = ap.parse_args()
    if args.login:
        login()
    elif args.url:
        join_meeting(args.url)
    else:
        ap.print_help()
        sys.exit(1)
