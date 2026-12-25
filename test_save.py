from agent.agent import make_mom, mom_to_markdown
from agent.storage import save_meeting, last_meetings
text = open("sample_transcript.txt", encoding="utf-8").read()
mom = make_mom(text)
mid = save_meeting(mom.title, ", ".join(mom.participants), text, mom_to_markdown(mom))
print("Meeting Neon me save ho gayi, id:", mid)
print("Pichli meetings:", last_meetings(10))
