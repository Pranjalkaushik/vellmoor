"""Self-checks for voice.py: python3 test_voice.py"""
import json
import time

import voice

seed = json.load(open("data/seed.json"))
v = voice.assign(seed["characters"])
assert len(set(v.values())) == len(v) and voice.DM_VOICE not in v.values(), "voices must be unique"
kinds = {cid: voice.kind_of(c) for cid, c in seed["characters"].items()}
print({k: sum(1 for x in kinds.values() if x == k) for k in voice.PROFILES})
assert voice.clean('*grins* "Find Lem (LEM) at [SD]."') == "Find Lem at ."

# no overlap: a new play() kills the clip that is still running
p = voice.Voice()
p.on, p.exe, p.player = True, "sleep", None  # one process per clip (no paplay pipe) for this check
import subprocess
real = subprocess.Popen
started = []
subprocess.Popen = lambda cmd, **k: started.append(real(["sleep", "5"])) or started[-1]
p.play([("one", ("v", 1, 1)), ("two", ("v", 1, 1))])
time.sleep(0.2)
p.play([("three", ("v", 1, 1))])
time.sleep(0.2)
assert started[0].poll() is not None and len(started) == 2, "first clip cut, its queued 'two' never started"
p.stop()
time.sleep(0.1)
assert all(s.poll() is not None for s in started)
subprocess.Popen = real
print("voice ok")


# stage directions are never read aloud
assert voice.clean("*peers at the shield* Ten gold, duckling.") == "Ten gold, duckling."
assert voice.clean("**sighs** Fine. *taps the counter*") == "Fine."
assert voice.clean("*leans in, lowering her voice\nListen close.") == "Listen close."
assert voice.clean("Hello *waves*\n*smiles* Come in.") == "Hello Come in."
print("clean ok")
