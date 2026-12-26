"""Test: MOM + transcript PDF apne hi email par bhejo."""
from agent.mailer import send_minutes
import os
# Sample PDF banao agar na ho
for name, text in [("Minutes-of-Meeting.pdf","Minutes of Meeting - test"),
                   ("Meeting-Transcript.pdf","Meeting Transcript - test")]:
    if not os.path.exists(name):
        open(name,"wb").write(b"%PDF-1.4\n% MeetMinutes test\n")
res = send_minutes(["zeeshan.ali.khan1718@gmail.com"], "Test Meeting",
                   "Minutes-of-Meeting.pdf", "Meeting-Transcript.pdf",
                   "Ye MeetMinutes ka test email hai.")
print("Email bhej diya:", res)
