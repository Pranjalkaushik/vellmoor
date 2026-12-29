"""/voice: eSpeak NG reads the DM's scene changes and the characters' lines aloud, one clip at a time.
Every character gets a fixed voice (variant, pitch, speed) from their gender and age, unique across the cast."""
import os
import re
import shutil
import subprocess
import threading

from refs import TOKEN

# MBROLA voices (concatenated recordings of real speakers, no AI) sound far less robotic than eSpeak's own formant voices;
# used when installed (the Docker image has them), else eSpeak's built-in variants
MBROLA = all(os.path.exists(f"/usr/share/mbrola/{v}") for v in ("us1", "us2", "us3", "en1"))
DM_VOICE = ("mb-en1", 40, 145) if MBROLA else ("en+m3", 30, 150)
# female MBROLA voices from other languages that eSpeak maps onto English (a light accent); each only if installed
MEN = ["mb-us2", "mb-us3", "mb-en1"] + [f"mb-{v}-en" for v in ("de2", "fr1", "nl2", "sw1", "de6")
                                         if os.path.exists(f"/usr/share/mbrola/{v}")]
WOMEN = ["mb-us1"] + [f"mb-{v}-en" for v in ("de1", "fr4", "de5", "sw2", "pl1", "hu1", "de3") if os.path.exists(f"/usr/share/mbrola/{v}")]
FEMALE = re.compile(r"\b(she|her|hers|woman|women|girl|lady|sister|granny|grandmother|mother|maid|queen|priestess|wife|daughter|matron|crone|witch)\b", re.I)
MALE = re.compile(r"\b(he|his|him|man|men|boy|lord|king|brother|grandfather|father|husband|son|monk|priest)\b", re.I)
OLD = re.compile(r"\b(old|elder|elderly|aged|ancient|granny|grandmother|grandfather|crone|wrinkled|grey-haired|white-haired|stooped|wizened)\b", re.I)
YOUNG = re.compile(r"\b(child|boy|girl|urchin|kid|lad|lass)\b", re.I)  # not "young": a young adult isn't a child
# (variants, pitch 0-99, words per minute) per kind of voice
PROFILES = {
    "male": (MEN, 45, 160),
    "old_male": (MEN[::-1], 32, 135),
    "female": (WOMEN, 55, 160),
    "old_female": (WOMEN[::-1], 42, 135),
    "child": (WOMEN, 85, 175),
    "monster": (["mb-us3", "mb-us2"], 10, 125),
} if MBROLA else {
    "male": (["en+m1", "en+m2", "en+m4", "en+m5", "en+m6", "en+m7"], 38, 165),
    "old_male": (["en+m2", "en+m5", "en+m7"], 26, 140),
    "female": (["en+f1", "en+f2", "en+f3", "en+f4", "en+f5"], 62, 165),
    "old_female": (["en+f2", "en+f4", "en+f5"], 50, 140),
    "child": (["en+f3", "en+f1", "en+m4"], 80, 185),
    "monster": (["en+croak", "en+m7", "en+m1"], 12, 130),
}


def kind_of(c):
    """'male', 'old_female', 'child', 'monster'... from the character's own fixed data."""
    if c.get("kind") == "monster" or c.get("fixed", {}).get("type") == "monster":
        return "monster"
    text = f"{c.get('name', '')} {c.get('class', '')} {c.get('description', '')}"
    if c.get("fixed", {}).get("type") == "child" or YOUNG.search(text):
        return "child"
    female = len(FEMALE.findall(text)) > len(MALE.findall(text))
    return ("old_" if OLD.search(text) else "") + ("female" if female else "male")


def assign(chars):
    """{character id: (variant, pitch, speed)} - deterministic (sorted ids) and no two the same (the DM's included)."""
    used, out = {DM_VOICE}, {}
    count = {}
    for cid in sorted(chars):
        if cid == "player":
            continue
        k = kind_of(chars[cid])
        variants, pitch, speed = PROFILES[k]
        i = count[k] = count.get(k, -1) + 1
        step = i // len(variants)  # once every variant is taken, shift pitch up/down a few notches
        v = (variants[i % len(variants)], max(0, min(99, pitch + (step + 1) // 2 * 5 * (1 if step % 2 else -1))), speed)
        while v in used:
            v = (v[0], (v[1] + 3) % 100, v[2])
        used.add(v)
        out[cid] = v
    return out


def clean(text):
    """What is actually said: no *stage directions*, no citation codes, no speaker label."""
    # *stage directions*, **double** ones, and one the LLM never closed (runs to the end of the line)
    text = TOKEN.sub("", re.sub(r"\*+[^*\n]*(\*+|$)", " ", text, flags=re.M))
    return re.sub(r"\s+", " ", text).strip(" \"'")


class Voice:
    """Plays clips one after another on a worker thread. play() first cuts whatever is playing, so clips never overlap."""

    def __init__(self):
        self.on, self.proc, self.gen, self.lock = False, None, 0, threading.Lock()
        self.exe = shutil.which("espeak-ng") or shutil.which("espeak")  # some distros only ship the espeak name
        # eSpeak's own audio output connects to PipeWire's pulse socket from Docker but never opens a stream (silence);
        # writing a WAV and playing it with paplay works everywhere a pulse server does
        self.player = shutil.which("paplay")

    def stop(self):
        with self.lock:
            self.gen += 1  # the old worker sees this and quits before starting another clip
            if self.proc:
                self.proc.kill()
                self.proc = None

    def play(self, clips):
        """clips: [(text, (variant, pitch, speed))] spoken in order."""
        self.stop()
        if self.on and self.exe and clips:
            threading.Thread(target=self._run, args=(self.gen, clips), daemon=True).start()

    def _run(self, gen, clips):
        for text, (variant, pitch, speed) in clips:
            with self.lock:
                if gen != self.gen:
                    return
                cmd = [self.exe, "-v", variant, "-p", str(pitch), "-s", str(speed)] + (["--stdout"] if self.player else []) + ["--", text]
                synth = subprocess.Popen(cmd, stdout=subprocess.PIPE if self.player else subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                p = synth
                if self.player:
                    p = subprocess.Popen([self.player], stdin=synth.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    synth.stdout.close()  # paplay owns the pipe; killing it stops eSpeak too
                self.proc = p
            p.wait()
            synth.wait()
