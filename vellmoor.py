#!/usr/bin/env python3
"""Vellmoor - a terminal RPG with D&D 5e-lite rules and LLM-driven NPCs. Run: python3 vellmoor.py"""
import curses
import json
import os
import textwrap
import threading
import random
import re
import time
from pathlib import Path

import dice
import engine
import images
import voice
from dice import roll
from llm import LLM, PRESETS
from refs import TOKEN

CFG = Path.home() / ".config" / "vellmoor" / "config.json"


# ---------------- setup (runs in the same curses screen as the game) ----------------
def load_cfg():
    return json.loads(CFG.read_text()) if CFG.exists() else {}


def save_cfg(cfg):
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(cfg, indent=2))
    CFG.chmod(0o600)  # may hold an API key


def setup_llm(ui, cfg):
    saved = cfg.get("llm")
    keys = list(PRESETS)
    opts, previews = [], []
    if saved:
        opts.append(f"Use saved: {PRESETS[saved.get('preset', saved['provider'])]['label']} / {saved['model']}")
        previews.append({"lines": [("Reconnect with the settings you used last time.", "narr")]})
    for k in keys:
        pre = PRESETS[k]
        found = pre["env"] and os.environ.get(pre["env"])
        opts.append(pre["label"])
        previews.append({"lines": [(pre["label"], "good"), (f"Default model: {pre['model']}", "sys")]
                         + ([(f"Base URL: {pre['base_url']}", "sys")] if pre.get("base_url") else [])
                         + ([(f"API key found in ${pre['env']}", "good")] if found else
                            [(f"Needs an API key (${pre['env']})", "dim")] if pre["env"] else [("No API key needed.", "dim")])})
    opts.append("No LLM - play offline")
    previews.append({"lines": [("Play offline", "good"), ("NPCs use fixed lines; no /scene pictures.", "narr")]})
    while True:
        i = ui.menu("Connect an LLM", "Pick who voices the NPCs and narrates", opts, previews)
        if saved and i == 0:
            conf = saved
        else:
            i -= 1 if saved else 0
            if i == len(keys):
                return None
            k, pre = keys[i], PRESETS[keys[i]]
            conf = {"provider": k if k in ("claude", "claudecode") else "gemini" if k == "gemini" else "openai", "preset": k}
            if conf["provider"] == "openai":
                conf["base_url"] = ui.ask("Connect an LLM", "Base URL", pre["base_url"])
            conf["model"] = ui.ask("Connect an LLM", "Model name", pre["model"])
            env_key = os.environ.get(pre["env"], "") if pre["env"] else ""
            key = env_key or (ui.ask("Connect an LLM", "API key (leave empty if none)", secret=True)
                              if k not in ("ollama", "lmstudio", "claudecode") else "")
            store = bool(key) and not env_key and ui.menu("Connect an LLM", "Save this key in ~/.config/vellmoor?", ["No", "Yes"]) == 1
            cfg["llm"] = {**conf, "api_key": key if store else ""}
            save_cfg(cfg)
            conf = {**conf, "api_key": key}
        key = conf.get("api_key") or os.environ.get(PRESETS[conf.get("preset", conf["provider"])]["env"] or "-", "")
        if not key and conf["provider"] not in ("openai", "claudecode"):
            key = ui.ask("Connect an LLM", "API key", secret=True)
        llm = LLM(conf["provider"], conf["model"], key, conf.get("base_url", ""))
        ui.say("Testing connection...")
        try:
            ui.say("LLM says: " + llm.chat("Reply with one short word.", [{"role": "user", "content": "Say hello."}], 20).strip()[:60], "good")
            return llm
        except Exception as e:
            ui.say(f"Connection failed: {e}", "err")
            if ui.menu("Connect an LLM", "Connection failed. What now?", ["Try again", "Play offline"]) == 1:
                return None


def class_card(seed, cid):
    c, sp = seed["classes"][cid], seed["spells"]
    gear = ", ".join(seed["items"][e["id"]]["name"] + (f" x{e['qty']}" if e["qty"] > 1 else "") for e in c["items"])
    return {"image": class_portrait(cid), "lines": [
        (c["name"], "good"), (c["blurb"], "narr"),
        (f"Hit die d{c['hit_die']}   Spell slots {sum(seed['progression'][cid]['slots'][0]) or '-'}   Main ability {c['priority'][0].upper()}", "sys"),
        (f"Skills: {', '.join(c['skills'])}", "sys")]
        + ([(f"Spells: {', '.join(sp[s]['name'] for s in c['spells'])}", "sys")] if c["spells"] else [])
        + [(f"Gear: {gear}", "dim")]}


def class_portrait(cid, kind="classes"):
    rel = engine.PORTRAITS.get(kind, {}).get(cid)
    return str(engine.HERE / rel) if rel and (engine.HERE / rel).exists() else None


def create_character(ui, seed):
    name = ""
    while not name:
        name = ui.ask("Create your character", "Name")[:30]
    races, classes = list(seed["races"]), list(seed["classes"])
    race = races[ui.menu("Create your character", f"{name}'s race", [seed["races"][r]["name"] for r in races],
                         [{"image": class_portrait(r, "races"), "lines": [(seed["races"][r]["name"], "good"), (seed["races"][r]["blurb"], "narr")]}
                          for r in races])]
    cls = classes[ui.menu("Create your character", f"{name}'s class", [seed["classes"][c]["name"] for c in classes],
                          [class_card(seed, c) for c in classes])]
    method = ui.menu("Create your character", "Ability scores (assigned by your class's priorities)",
                     ["Standard array", "Roll 4d6, drop lowest"],
                     [{"lines": [("15, 14, 13, 12, 10, 8", "good"), ("Reliable and balanced.", "narr")]},
                      {"lines": [("Roll 4d6 six times, keep the best three dice each time.", "narr"), ("Can be great - or not.", "dim")]}])
    while True:
        scores = [15, 14, 13, 12, 10, 8] if method == 0 else [roll("4d6kh3")[0] for _ in range(6)]
        p = engine.create_player(name, race, cls, scores)
        card = class_card(seed, cls)
        card["lines"] = [(f"{p['name']}, {p['race']} {p['class']}", "good"),
                         ("  ".join(f"{a.upper()} {v}({engine.mod(v):+d})" for a, v in p["abilities"].items()), "sys"),
                         (f"HP {p['max_hp']}   Speed {p['speed']} ft   Spell slots {sum(p['slots']) or '-'}", "sys")] + card["lines"][3:]
        c = ui.menu("Create your character", "Keep this character?", ["Keep", "Reroll scores" if method == 1 else "Start over"], [card, card])
        if c == 0:
            return p
        if method == 0:
            return create_character(ui, seed)


def choose_scenario(ui, seed):
    sc = list(seed["scenarios"].values())
    dm = str(engine.HERE / engine.PORTRAITS["dm"]) if engine.PORTRAITS.get("dm") else None
    previews = [{"image": dm, "lines": [(s["title"], "good"), (s["background"], "narr"), ("Mission: " + s["mission"], "sys")]} for s in sc]
    return sc[ui.menu("Choose your scenario", "Where does your story begin?", [s["title"] for s in sc], previews)]


def worlds_dir():
    """Where named worlds live. In Docker only /saves reaches your disk (make start)."""
    return "/saves" if os.path.isdir("/saves") else os.path.expanduser("~/.local/share/vellmoor/worlds")


def save_path(typed):
    """A world name (or, for those who want one, a folder path) -> absolute save folder. A plain name is a folder under
    worlds_dir(); an old relative save folder that exists here still opens."""
    path = os.path.expanduser(typed.strip())
    if path and not os.path.isabs(path):
        here = os.path.abspath(path)
        path = here if engine.is_save_dir(here) and not os.path.isdir("/saves") else \
            os.path.join(worlds_dir(), path.removeprefix("saves/"))
    return path


def setup(ui):
    """The whole start-up flow inside the TUI. Returns a ready Game, or None to quit."""
    cfg = load_cfg()
    llm = setup_llm(ui, cfg)
    last = cfg.get("last_save", "")
    opts = ["Start a new game"] + ([f"Continue {os.path.basename(last)}", "Continue another world"] if last else ["Continue a world"])
    i = ui.menu("Vellmoor", "Continue or start a new game?", opts)
    if i == 0:
        while True:
            docker = os.path.isdir("/saves")  # inside the container only /saves reaches your disk (make start)
            path = save_path(ui.ask("New game", "Name your world - every tale is kept in its own world (e.g. Ashen Vale)"))
            err = engine.check_new_game_dir(path) if path else "Your world needs a name."
            if not err:
                try:  # fail here with a message, not later with a crash after character creation
                    Path(path).mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    err = f"Can't create {path} ({e.strerror})." + (" In Docker, use a folder under /saves, e.g. /saves/game1." if docker else "")
            if err:
                ui.say(err, "err")
                continue
            if engine.is_save_dir(path) and ui.menu("New game", f"A world named {os.path.basename(path)} already exists. Unmake it and begin anew?",
                                                    ["No, pick another name", "Yes, erase it"]) != 1:
                continue
            break
        seed = engine.load_seed()
        player = create_character(ui, seed)
        ui.say("Generating the world (locations, characters, memories)...")
        engine.build_world(path)
        engine.write_json(Path(path) / "characters" / "player" / "character.json", player)
        engine.write_memories(path, "player", {}, "seed")
        game = engine.Game(path, llm)
        game.start(choose_scenario(ui, seed))
    else:
        path = save_path(last if (last and i == 1) else ui.ask("Continue", "Which world do you return to?"))
        if not engine.is_save_dir(path) or not engine.read_json(Path(path) / "save.json").get("started"):
            ui.menu("Continue", f"No world named {os.path.basename(path)} was found.", ["Quit"])
            return None
        game = engine.Game(path, llm)
        if game.state.get("dead"):
            ui.menu("Continue", "That character is dead. Start a new game.", ["Quit"])
            return None
    cfg["last_save"] = path  # absolute: a relative one meant different folders on the host and in Docker
    save_cfg(cfg)
    return game


def main():
    def run(scr):
        game = setup(SetupUI(scr))
        if game:
            tui = TUI(scr, game)
            try:
                tui.loop()
            finally:
                tui.voice.stop()  # don't keep talking after the game closes
        return game
    if curses.wrapper(run):
        print("Game saved. Farewell.")


# ---------------- curses TUI ----------------
# Layout (matches the sketch):  status | DM text + DM avatar | portrait + dialogue | inventory grid or prompt history
#                               | left hand, right hand, belt 1-3 | input
STYLES = {"sys": curses.COLOR_WHITE, "narr": curses.COLOR_WHITE, "place": curses.COLOR_CYAN, "react": curses.COLOR_MAGENTA, "you": curses.COLOR_YELLOW, "act": curses.COLOR_YELLOW,
          "err": curses.COLOR_RED, "combat": curses.COLOR_MAGENTA, "good": curses.COLOR_GREEN, "dim": curses.COLOR_BLUE,
          "map": curses.COLOR_YELLOW, "event": curses.COLOR_YELLOW, "dice": curses.COLOR_YELLOW}
GRID_COLS, GRID_ROWS, PORT_W = 13, 2, 40
# art colour codes -> (256-colour, 8-colour fallback)
ART_COLORS = {"r": (196, curses.COLOR_RED), "g": (34, curses.COLOR_GREEN), "b": (33, curses.COLOR_BLUE), "y": (226, curses.COLOR_YELLOW),
              "m": (201, curses.COLOR_MAGENTA), "c": (51, curses.COLOR_CYAN), "w": (255, curses.COLOR_WHITE), "k": (242, curses.COLOR_BLUE),
              "o": (208, curses.COLOR_YELLOW), "n": (130, curses.COLOR_YELLOW), "p": (213, curses.COLOR_MAGENTA), "s": (223, curses.COLOR_WHITE)}
# when the LLM gave no colour grid (map, offline art): colour by character type
CHAR_CLASS = {**dict.fromkeys("~", "c"), **dict.fromkeys(",;\"'", "g"), **dict.fromkeys("^", "w"), **dict.fromkeys("/\\", "k"),
              **dict.fromkeys("=", "o"), **dict.fromkeys("|-+_", "n"), **dict.fromkeys("@", "r"), **dict.fromkeys("*%", "y"),
              **dict.fromkeys("#", "k"), **dict.fromkeys("o0O8", "y"), **dict.fromkeys(".:`", "k"), **dict.fromkeys("[]()", "w")}
MIN_W, MIN_H = 90, 34  # full layout; below this the compact one (phones in landscape)
TINY_W, TINY_H = 60, 20  # compact floor; below it (phone in portrait, or keyboard up) the phone layout
PHONE_W, PHONE_H = 30, 12  # phone layout floor
SPIN = "|/-\\"
DICE = engine.HERE / "assets" / "dice" / "frames"  # CC0 d20 animation, see assets/dice/README.md
DICE_ROLLS, DICE_FRAMES = 20, 12
DICE_H, DICE_W = 4, 8  # the d20 in the game log: 4 lines tall, 8x8 pixels (1 line is only 2 pixels - unreadable)


# citation colours, one per kind so a glance tells them apart: (character) [place] {object} -> (256-colour, 8-colour)
REF_COLORS = {"(": (213, curses.COLOR_MAGENTA), "[": (45, curses.COLOR_CYAN), "{": (214, curses.COLOR_YELLOW),
              "<": (141, curses.COLOR_BLUE)}  # spells and item magic
COMMANDS = sorted({c.split()[0] for c, _ in engine.HELP} | {"/inv", "/i", "/drink", "/move", "/quests"})


def complete(buf, cycle=None, game=None):
    """Tab on '/xx': one match -> fill it in; several -> extend to the common prefix, then cycle through them.
    Tab after '[' / '(' / '{' / '<' (plus any letters of a code or name): places / characters / objects / spells and item
    magic -> '[SD] '.
    Returns (buf, hint, cycle); pass cycle back on the next Tab."""
    if cycle and buf in cycle:
        return cycle[(cycle.index(buf) + 1) % len(cycle)], "  " + " ".join(cycle), cycle
    opener = max("([{<", key=buf.rfind)
    at = buf.rfind(opener)
    if game and at >= 0 and not any(c in buf[at:] for c in ")]}>") and len(buf) - at <= 30:  # names may have spaces ("<Fire Bo")
        typed = buf[at + 1:].lower()
        close = {"(": ")", "[": "]", "{": "}", "<": ">"}[opener]
        cands = [(c, n) for c, n in game.candidates(opener) if c.lower().startswith(typed) or n.lower().startswith(typed)
                 or n.lower().removeprefix("the ").startswith(typed)]
        if not cands:
            return buf, "  (no match)", None
        full = [buf[:at] + f"{opener}{c}{close} " for c, _ in cands]
        hint = "  " + "  ".join(f"{opener}{c}{close} {n}" for c, n in cands)
        return (full[0], "", None) if len(cands) == 1 else (full[0], hint, full)
    if not buf.startswith("/") or " " in buf:
        return buf, "", None
    matches = [c for c in COMMANDS if c.startswith(buf.lower())]
    if not matches:
        return buf, "  (no match)", None
    if len(matches) == 1:
        return matches[0] + " ", "", None
    prefix = os.path.commonprefix(matches)
    if len(prefix) > len(buf):
        return prefix, "  " + " ".join(matches), None
    return matches[0], "  " + " ".join(matches), matches


def is_dialogue(style):
    return style == "you" or style.startswith("npc:")


def pane_of(style):
    """dlg = dialogue box, dm = the DM's own narration, sys = everything else (rules, rolls, errors) under the prompt log."""
    return "dlg" if is_dialogue(style) else "dm" if style in DM_LEGEND else "sys"


DM_LEGEND = {"place": "Place", "narr": "Story", "react": "Characters", "event": "Scene change"}  # DM text colours


TYPE_DELAY = 0.01  # seconds per character for the typing effect
SCROLL_KEYS = {"d": "dm", "n": "dlg", "g": "sys"}  # D/N/G then Up/Down scrolls that box (terminals can't report held key combos)


def place_labels(labels, h, w):
    """[name, fx, fy] (fractions of the image) -> (row, col, "[name]") centred on the spot, nudged to a free row if they'd overlap."""
    taken, out = {}, []
    for name, fx, fy in labels:
        text = f"[{name}]"[:w]
        x = min(max(0, round(fx * w) - len(text) // 2), w - len(text))
        y0 = min(h - 1, round(fy * h))
        for y in sorted(range(h), key=lambda r: abs(r - y0)):
            if all(x + len(text) < a or b < x for a, b in taken.get(y, [])):
                taken.setdefault(y, []).append((x, x + len(text)))
                out.append((y, x, text))
                break
    return out


class TUI:
    def __init__(self, scr, game):
        self.s, self.g = scr, game
        log = [(game.cite(t) if s != "map" else t, s) for t, s in game.state.get("log", [])][-300:]
        dm = [m for m in log if pane_of(m[1]) == "dm"]
        self.dm = [m for i, m in enumerate(dm) if not (i and m[1] == "place" and m == dm[i - 1])]  # copies older runs stacked
        self.dlg = [m for m in log if pane_of(m[1]) == "dlg"]
        self.sys = [m for m in log if pane_of(m[1]) == "sys"]
        self.pending = self.scroll_mode = None
        self.buf, self.hist, self.hpos = "", [], 0
        self.scroll, self.pane, self.show_inv = {"dm": 0, "dlg": 0, "sys": 0}, "dm", False
        self.voice, self.voices = voice.Voice(), voice.assign(game.chars)
        self.voice.on = bool(load_cfg().get("voice"))  # /voice is remembered between runs
        self.init_colors()

    def init_colors(self):
        curses.start_color()
        curses.use_default_colors()
        self.pairs = {}
        for i, (name, fg) in enumerate(STYLES.items(), 1):
            curses.init_pair(i, fg, -1)
            self.pairs[name] = curses.color_pair(i)
        # 11 attitude steps: red (-100) -> white (0) -> green (+100)
        for i in range(11):
            t = i / 5 - 1
            if curses.COLORS >= 256:
                r, g, b = (5, round(5 * (1 + t)), round(5 * (1 + t))) if t < 0 else (round(5 * (1 - t)), 5, round(5 * (1 - t)))
                fg = 16 + 36 * r + 6 * g + b
            else:
                fg = [curses.COLOR_RED, curses.COLOR_RED, curses.COLOR_MAGENTA, curses.COLOR_YELLOW, curses.COLOR_WHITE,
                      curses.COLOR_WHITE, curses.COLOR_WHITE, curses.COLOR_CYAN, curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_GREEN][i]
            curses.init_pair(20 + i, fg, -1)
        self.art_pairs, self.imgs, self.last_imgs = {}, [], []
        for i, (code, (c256, c8)) in enumerate(ART_COLORS.items()):
            curses.init_pair(60 + i, c256 if curses.COLORS >= 256 else c8, -1)
            self.art_pairs[code] = curses.color_pair(60 + i) | curses.A_BOLD
        self.overlay, self.ov_scroll, self.hint, self.cycle = None, 0, "", None
        for i, (o, (c256, c8)) in enumerate(REF_COLORS.items()):
            curses.init_pair(80 + i, c256 if curses.COLORS >= 256 else c8, -1)
            self.pairs["ref" + o] = curses.color_pair(80 + i) | curses.A_BOLD
        for n, c in (("bar_g", curses.COLOR_GREEN), ("bar_y", curses.COLOR_YELLOW), ("bar_r", curses.COLOR_RED), ("bar_b", curses.COLOR_BLUE)):
            curses.init_pair(40 + len(self.pairs), c, -1)
            self.pairs[n] = curses.color_pair(40 + len(self.pairs))

    # ----- drawing helpers -----
    def attr(self, style):
        if style.startswith(("npc:", "tag:")):  # tag: = attitude colour outside the dialogue pane
            hl = curses.A_REVERSE | curses.A_BOLD if style.endswith("!") else 0  # "!": the line that gave a quest
            return curses.color_pair(20 + round((int(style[4:].rstrip("!")) + 100) / 20)) | hl
        if style.startswith("dice"):  # "dice:<roll>:<frame>" anchors the picture; "dice" = its text lines
            return self.pairs["dice"] | curses.A_BOLD
        return self.pairs.get(style, 0) | (curses.A_BOLD if style == "event" else 0)

    def put(self, y, x, text, attr=0):
        h, w = self.s.getmaxyx()
        if 0 <= y < h and 0 <= x < w:
            try:  # the bottom-right cell writes but raises (cursor can't advance): caught below
                self.s.addnstr(y, x, text, w - x, attr)
            except curses.error:
                pass

    def cursor(self, y, x):
        """Move the text cursor; off-screen (a tiny or just-resized phone terminal) is ignored instead of crashing."""
        try:
            self.s.move(y, x)
        except curses.error:
            pass

    def box(self, y, x, h, w, title="", attr=None):
        a = self.pairs["dim"] if attr is None else attr
        self.put(y, x, "┌" + "─" * (w - 2) + "┐", a)
        for i in range(1, h - 1):
            self.put(y + i, x, "│", a)
            self.put(y + i, x + w - 1, "│", a)
        self.put(y + h - 1, x, "└" + "─" * (w - 2) + "┘", a)
        if title:
            self.put(y, x + 2, f" {title} "[: w - 4], a | curses.A_BOLD)

    def log_in(self, y, x, h, w, msgs, key):
        """Wrapped, bottom-aligned, scrollable message log inside a box's interior."""
        self.rects[key] = (y, x, h, w)
        lines = []
        for text, style in msgs:
            if style == "map":  # ASCII art: never wrap
                lines.append((text[:w], style))
            else:
                lines += [(ln, style) for ln in textwrap.wrap(text, max(10, w), subsequent_indent="  ") or [""]]
        self.scroll[key] = max(0, min(self.scroll[key], len(lines) - h))
        end = len(lines) - self.scroll[key]
        shown = lines[max(0, end - h): end]
        for i, (ln, style) in enumerate(shown):
            self.put_refs(y + i, x, ln, self.attr(style), style != "map")
            if style.startswith("dice:") and i + DICE_H <= len(shown):  # only when the whole die fits in the box
                _, row, frame = style.split(":")
                self.image_in(y + i, x, DICE_H, DICE_W, DICE / f"r{int(row):02d}_f{int(frame):02d}.png", fill=True, crisp=True)

    def put_refs(self, y, x, text, attr, refs=True):
        """A line of text with its (character) [place] {object} citations in their kind's colour."""
        pos = 0
        for m in TOKEN.finditer(text) if refs else ():
            if not self.g.is_code(m.group(1), m.group(2)):
                continue
            self.put(y, x + pos, text[pos:m.start()], attr)
            self.put(y, x + m.start(), m.group(0), self.pairs["ref" + m.group(1)])
            pos = m.end()
        self.put(y, x + pos, text[pos:], attr)

    def image_in(self, y, x, h, w, path, labels=(), fill=False, crisp=False):
        """Queue an image; flush_images() paints it after curses refreshes (curses can't address enough colour pairs)."""
        try:
            rows = images.render(path, w, h, fill, crisp)
        except OSError:  # didder missing or built for another CPU (Termux on ARM): no pictures, say so quietly
            if not crisp:  # the dice just don't show
                self.put(y + h // 2, x + max(0, (w - 12) // 2), "(no picture)"[:w], self.pairs["dim"])
            return
        except Exception as e:  # unreadable file, didder failing (show its own message)
            why = (getattr(e, "stderr", b"") or b"").decode(errors="replace").strip().splitlines()[-1:] or [str(e)]
            self.put(y, x, f"(image error: {why[0]})"[:w], self.pairs["err"])
            return
        top = y + max(0, (h - len(rows)) // 2)
        left = x + max(0, (w - max((len(r) for r in rows), default=0)) // 2)
        self.imgs.append((top, left, path, rows[:h], labels))

    def flush_images(self):
        """Paint queued images with raw 256-colour escapes, two pixels per cell ('▀' = top fg, bottom bg).
        curses keeps those cells blank, so it never repaints over them; when the set of images changes we
        force a full curses repaint first so no stale pixels are left behind."""
        key = [(t, l, len(r), len(r[0]) if r else 0) for t, l, _, r, _ in self.imgs]  # same-size frames overwrite fully: no repaint
        if key != self.last_imgs:
            self.s.clearok(True)
        self.last_imgs = key
        self.s.refresh()
        self.paint_imgs(self.imgs)

    def paint_imgs(self, imgs, clear=()):
        """Write images straight to the terminal; `clear` = (top, left, h, w) areas to blank first (a moved die)."""
        if not imgs and not clear:
            return
        cy, cx = self.s.getyx()
        out = [f"\x1b[0m\x1b[{t + i + 1};{l + 1}H" + " " * w for t, l, h, w in clear for i in range(h)]
        for top, left, _, rows, labels in imgs:
            for i, row in enumerate(rows):
                out.append(f"\x1b[{top + i + 1};{left + 1}H")
                out += ["\x1b[0m " if t < 0 and b < 0 else f"\x1b[38;5;{b};49m▄" if t < 0  # -1 = transparent
                        else f"\x1b[38;5;{t};{'49' if b < 0 else f'48;5;{b}'}m▀" for t, b in row]
                out.append("\x1b[0m")
            hl = f"[{(self.overlay or {}).get('highlight')}]"
            for ly, lx, text in place_labels(labels, len(rows), len(rows[0]) if rows else 0):
                style = "1;30;103" if hl.startswith(text) else "1;97;40"  # a searched-for place: black on bright yellow
                out.append(f"\x1b[{top + ly + 1};{left + lx + 1}H\x1b[{style}m{text}\x1b[0m")
        out.append(f"\x1b[{cy + 1};{cx + 1}H")
        os.write(1, "".join(out).encode())

    def map_key(self, ch):
        """One key on the map screen. Typing builds a search (place name or code); Enter finds it. When the place is the way
        into its own page, 1/2... picks: open that page or find the place."""
        ov = self.overlay
        ask, q = ov.get("ask"), ov.get("query", "")
        if ch == "\x1b":  # Esc: drop the question / the search, else close the map
            if ask or q:
                ov.update(ask=None, query="", msg="")
            else:
                self.overlay = None
        elif ask:
            if isinstance(ch, str) and ch.isdigit() and 1 <= int(ch) <= len(ask):
                self.overlay = ask[int(ch) - 1][1]
        elif ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
            self.overlay = self.g.map_overlay(ov["page"] + (1 if ch == curses.KEY_RIGHT else -1))
        elif ch in ("\n", "\r", curses.KEY_ENTER):
            r = self.g.map_find(q)
            if "overlay" in r:
                self.overlay = r["overlay"]
            else:
                ov.update(ask=r.get("ask"), msg=r.get("error", ""))
        elif ch in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            ov["query"] = q[:-1]
        elif isinstance(ch, str) and ch.isprintable():
            ov.update(query=q + ch, msg="")

    def map_zoom(self, y, x, h, w, name):
        """The world map zoomed in on a place: render the map large (cached) and cut out the cells around its label."""
        page, lab = engine.map_page(name)
        img = lab and engine.PORTRAITS["maps"][page].get("image")
        if not img or not (engine.HERE / img).exists() or not 0 < lab[1] < 1:  # its page has no picture yet
            return
        try:
            bw = max(w * 3, 120)  # about a third of the map across the box: the place plus its surroundings
            if getattr(self, "_map_big", (None,))[0] != (bw, img):  # drawn every frame: keep the big render in memory
                self._map_big = ((bw, img), images.render(engine.HERE / img, bw, 10 ** 4, smooth=True))
            big = self._map_big[1]
        except Exception as e:
            self.put(y, x, f"(image error: {e})"[:w], self.pairs["err"])
            return
        bw, bh = len(big[0]), len(big)
        cx, cy = round(lab[1] * bw), round(lab[2] * bh)
        left, top = max(0, min(bw - w, cx - w // 2)), max(0, min(bh - h, cy - h // 2))
        rows = [r[left:left + w] for r in big[top:top + h]]
        mark = [(name, (cx - left) / max(1, len(rows[0])), 1.0)]  # its name along the bottom, not over the place itself
        self.imgs.append((y, x, "map", rows, mark))

    def art_in(self, y, x, h, w, art, fill=False):
        """Draw {"image"} via didder, or {"art", "colors"} centred; each char coloured by the LLM's grid or by its type."""
        if "image" in art:
            return self.image_in(y, x, h, w, art["image"], art.get("labels", ()), fill)
        if "art" not in art:  # a map page with no picture yet: just its labels where the rooms will be
            hl = f"[{(self.overlay or {}).get('highlight')}]"
            for ly, lx, text in place_labels(art.get("labels", ()), h, w):
                self.put(y + ly, x + lx, text, curses.A_BOLD | (self.pairs["event"] | curses.A_REVERSE if hl.startswith(text) else 0))
            return
        rows = art["art"].split("\n")[:h]
        cols = (art.get("colors") or "").split("\n")
        top = y + max(0, (h - len(rows)) // 2)
        left = x + max(0, (w - max((len(r) for r in rows), default=0)) // 2)
        for i, r in enumerate(rows):
            crow = cols[i] if i < len(cols) else ""
            for j, ch in enumerate(r[:w]):
                if ch != " ":
                    code = crow[j] if j < len(crow) and crow[j] in self.art_pairs else CHAR_CLASS.get(ch, "w")
                    self.put(top + i, left + j, ch, self.art_pairs[code])

    def dice_text(self, rolls, final):
        """One short line for the game log: each roll's result (random faces while it tumbles)."""
        parts = []
        for label, result, text in rolls[:4]:
            if final:
                nat = label == "d20" and "[" in text
                parts.append(f"{label} = {result}" + (" CRIT!" if nat and result == 20 else " FUMBLE!" if nat and result == 1 else ""))
            else:
                m = re.search(r"d(\d+)", label)
                parts.append(f"{label} = {random.randint(1, int(m.group(1)) if m else 20)}")
        return "   ".join(parts) + ("  ..." if len(rolls) > 4 else "")

    def roll_dice(self, new):
        """The d20 in the game log: tumble through a random roll's frames, then the results stay beside it."""
        row, pad = random.randrange(DICE_ROLLS), " " * (DICE_W + 1)
        top = len(self.sys)
        self.sys += [("", f"dice:{row}:2")] + [("", "dice")] * (DICE_H - 1)  # the picture's lines; results beside its middle
        self.draw()
        for f in range(2, DICE_FRAMES - 2):  # the first and last 2 frames are skipped
            final = f == DICE_FRAMES - 3
            self.sys[top] = ("", f"dice:{row}:{f}")
            self.sys[top + DICE_H // 2] = (pad + self.dice_text(new, final), "dice")
            self.paint_log("sys")
            time.sleep(0.07)

    def stats_panel(self, y, x, h, w, st):
        """Character stats: who you are, HP, AC, XP, slots, movement (and the fight's state line in combat)."""
        self.box(y, x, h, w, "Character")
        iw, bold = w - 4, curses.A_BOLD
        rows = [(f"{st['name']} - {st['race']} {st['class']} {st['level']}", bold)]
        nxt = f"/{engine.XP_LEVELS[st['level']]}" if st["level"] < 20 else ""
        rows += [None, (f"AC {st['ac']}  XP {st['xp']}{nxt}  Move {st['move']}/{st['speed']}", 0)]
        if st["slots"]:
            left = self.g.player['slots']
            rows.append(('Slots ' + '  '.join(f'L{i + 1} ' + '●' * left[i] + '○' * (n - left[i]) for i, n in enumerate(self.g.max_slots()) if n), 0))
        if st["teams"]:  # in a fight: your side (green) x their side (red); otherwise "Party:" and your side. Names wrapped whole
            mine, theirs = st["teams"]
            segs = ([] if theirs else [("Party:", self.pairs["dim"])]) \
                + [(n + ("," if i < len(mine) - 1 else ""), self.pairs["good"] | bold) for i, n in enumerate(mine)] + [("x", bold)] * bool(theirs) \
                + [(n + ("," if i < len(theirs) - 1 else ""), self.pairs["err"] | bold) for i, n in enumerate(theirs)]
            line, used = [], 0
            for text, a in segs:
                if line and used + 1 + len(text) > iw:
                    rows.append(line)
                    line, used = [], 0
                line.append((text, a))
                used += len(text) + (1 if used else 0)
            rows.append(line)
        for i, r in enumerate(rows[: h - 2]):
            if r is None:  # the HP bar
                hp = f" {st['hp']}/{st['max_hp']}" + (f"+{st['temp_hp']}" if st["temp_hp"] else "")
                self.put(y + 1 + i, x + 2, "HP", bold)
                self.bar(y + 1 + i, x + 5, st["hp"], st["max_hp"], max(1, iw - 3 - len(hp)), ("bar_g", "bar_y", "bar_r"))
                self.put(y + 1 + i, x + 2 + iw - len(hp), hp, bold)
            elif isinstance(r, list):  # coloured segments, space-separated
                cx = x + 2
                for text, a in r:
                    self.put(y + 1 + i, cx, text[: x + 2 + iw - cx], a)
                    cx += len(text) + 1
            else:
                self.put(y + 1 + i, x + 2, r[0][:iw], r[1])

    def positions_panel(self, y, x, h, w, st):
        """Who stands where in this place: (CODE) people and (YOU); in a fight only
        the combatants. Labels that would overlap slide to the nearest free row."""
        self.box(y, x, h, w, "Battlefield" if self.g.combat else "Positions", self.pairs["combat"] if self.g.combat else None)
        iw, ih = w - 2, h - 2
        style = {"you": self.pairs["good"] | curses.A_BOLD, "ally": self.pairs["good"], "foe": self.pairs["err"] | curses.A_BOLD}
        order = {"you": 0, "foe": 1, "ally": 1, "dead": 3}
        taken = {}  # row -> [(start, end)]
        for label, fx, fy, kind in sorted(st["positions"], key=lambda r: order.get(r[3], 2)):
            label = label[:iw]
            cx = round(fx * (iw - len(label)))
            row = round(fy * (ih - 1))
            for r in sorted(range(ih), key=lambda r: abs(r - row)):  # nearest row where it doesn't overlap
                if all(cx + len(label) < a or cx > b for a, b in taken.get(r, [])):
                    taken.setdefault(r, []).append((cx, cx + len(label)))
                    shown = "".join(ch + "\u0336" for ch in label) if kind == "dead" else label  # dead: struck through
                    self.put(y + 1 + r, x + 1 + cx, shown, self.pairs["err"] if kind == "dead" else style.get(kind) or self.attr(kind))
                    break

    def effects_panel(self, y, x, h, w, st):
        """Active effects on you: spells, conditions, concentration, felt item magic and curses."""
        fx = st["effects"]
        self.box(y, x, h, w, f"Effects ({len(fx)})" if fx else "Effects")
        if not fx:
            self.put(y + 1, x + 2, "None"[: w - 4], self.pairs["dim"])
        for i, e in enumerate(fx[: h - 2]):
            more = i == h - 3 and len(fx) > h - 2
            self.put(y + 1 + i, x + 2, (f"+{len(fx) - i} more" if more else "- " + e)[: w - 4],
                     self.pairs["err"] if "CURSE" in e else self.pairs["combat"] if "(" in e and "rds" in e else 0)

    def time_panel(self, y, x, h, w, st):
        """Time of day and where you are."""
        self.box(y, x, h, w, "Time")
        day, _, hhmm = st["clock"].rpartition(" ")
        rows = [(f"{hhmm}  {st['period']}", self.pairs["map"] | curses.A_BOLD), (day, 0), (f"@ {st['location']}", self.pairs["dim"])]
        if st["mission"]:
            rows.append((st["mission"] + ("  [COMPLETE]" if st["completed"] else ""), self.pairs["good"] if st["completed"] else self.pairs["dim"]))
        for i, (t, a) in enumerate(rows[: h - 2]):
            self.put(y + 1 + i, x + 2, t[: w - 4], a)

    def bar(self, y, x, cur, mx, width, colors):
        frac = cur / mx if mx else 0
        fill = round(frac * width)
        col = colors[0] if frac > 0.5 else colors[1] if frac > 0.25 else colors[2]
        self.put(y, x, "█" * fill, self.pairs[col] | curses.A_BOLD)
        self.put(y, x + fill, "░" * (width - fill), self.pairs["dim"])

    # ----- the screen -----
    def draw(self, waiting=""):
        self.s.erase()
        self.imgs, self.rects, self.faces = [], {}, {}  # faces: portrait areas that can shake ("you", "npc")
        H, W = self.s.getmaxyx()
        if H < PHONE_H or W < PHONE_W:
            self.put(0, 0, f"Terminal too small: {W}x{H}. Please resize to at least {PHONE_W}x{PHONE_H}.", curses.A_BOLD)
            self.s.refresh()
            return
        st, bold = self.g.status(), curses.A_BOLD
        phone = H < TINY_H or W < TINY_W  # stacked: DM, dialogue, game log, input; stats via /sheet, no pictures
        small = H < MIN_H or W < MIN_W  # compact: no "You" picture, 1-line hands/time bar, shorter log, narrower portrait
        port_w = min(PORT_W, W // 3) if small else PORT_W
        grid_h, hands_h, input_h = (5 if H < 26 else 7, 1, 3) if small else (1 + GRID_ROWS * 4, 5, 3)
        rest = H - grid_h - hands_h - input_h
        ch_h = (rest - rest * 2 // 5) * 85 // 100  # character row: 15% shorter than its old 3/5 share
        dm_h = max(rest - ch_h, min(10, rest - 6))  # the DM row (and your 2x2 panel) gets the freed rows, at least 10
        ch_h = rest - dm_h

        act = lambda k: self.pairs["good"] if (self.scroll_mode or self.pane) == k else None
        if phone:
            input_h, hands_h = 3, 0
            rest = H - input_h
            dm_h, dlg_h = rest * 7 // 20, rest * 3 // 10
            log_h = rest - dm_h - dlg_h
            self.box(0, 0, dm_h, W, "Dungeon Master" + (f" ({self.scroll['dm']})" if self.scroll["dm"] else ""), act("dm"))
            self.log_in(1, 2, dm_h - 2, W - 4, self.dm, "dm")
            fc = self.g.chars.get(st["focus"])
            who = f" {fc['name']} {fc['attitude']:+d}" if fc else ""
            self.box(dm_h, 0, dlg_h, W, ("Dialogue" + (f" with {st['talking']}" if st["talking"] else who))[: W - 6]
                     + (f" ({self.scroll['dlg']})" if self.scroll["dlg"] else ""), act("dlg"))
            self.log_in(dm_h + 1, 2, dlg_h - 2, W - 4, self.dlg, "dlg")
            y = dm_h + dlg_h
            if self.show_inv:
                self.box(y, 0, log_h, W, "Inventory", self.pairs["good"])
                text = "   ".join(f"{c} " + (f"{q}x " if q > 1 else "") + n for n, q, c in st["inventory"]) or "- empty -"
                for j, ln in enumerate(textwrap.wrap(text, W - 4)[: log_h - 2]):
                    self.put(y + 1 + j, 2, ln, bold)
            else:
                self.box(y, 0, log_h, W, "Game log  (/sheet, /help)", act("sys"))
                self.log_in(y + 1, 2, log_h - 2, W - 4, self.sys, "sys")
            y += log_h
        else:
            # [1] DM text, [2] you: stats | portrait / effects | time of day (2x2)
            y = 0
            act = lambda k: self.pairs["good"] if (self.scroll_mode or self.pane) == k else None
            aw = W * 2 // 5  # DM text 60%, your panel 40%
            self.box(y, 0, dm_h, W - aw, "Dungeon Master" + (f" (scrolled {self.scroll['dm']})" if self.scroll["dm"] else ""), act("dm"))
            self.log_in(y + 1, 2, dm_h - 2, W - aw - 4, self.dm, "dm")
            lx = W - aw - 3 - sum(len(v) + 4 for v in DM_LEGEND.values())  # colour legend on the top border, right-aligned
            if lx > 30:
                for k, v in DM_LEGEND.items():
                    self.put(y, lx, f" ■ {v} ", self.attr(k))
                    lx += len(v) + 4
            px, top_h = W - aw, max(dm_h // 2, dm_h - 5)  # bottom row (effects, time) keeps 3 lines; the rest goes to stats + portrait
            lw = aw * 3 // 5  # stats and effects get the wider column
            if small:  # stats only; time and effects move to the bar above the input
                self.stats_panel(y, px, dm_h, aw, st)
            else:
                self.stats_panel(y, px, top_h, lw, st)
                self.box(y, px + lw, top_h, aw - lw, "You")
                me = class_portrait(self.g.player.get("class_id")) or self.g.portrait("player", generate=False)["image"]
                self.image_in(y + 1, px + lw + 1, top_h - 2, aw - lw - 2, me)
                self.faces["you"] = (y + 1, px + lw + 1, top_h - 2, aw - lw - 2)
                self.effects_panel(y + top_h, px, dm_h - top_h, lw, st)
                self.time_panel(y + top_h, px + lw, dm_h - top_h, aw - lw, st)

            # [4] portrait, [5] dialogue
            y += dm_h
            fid = st["focus"] if st["focus"] in self.g.chars else None
            fc = self.g.chars[fid] if fid else None
            self.box(y, 0, ch_h, port_w, fc["name"] if fc else self.g.loc()["name"], self.attr(f"npc:{fc['attitude']}") if fc else None)
            if not fc:
                self.map_zoom(y + 1, 1, ch_h - 2, port_w - 2, self.g.loc()["name"])
            if fc:
                fighting = bool(self.g.combat) and fid in self.g.combat["order"]
                self.art_in(y + 1, 1, ch_h - (4 if fighting else 3), port_w - 2, self.g.portrait(fid, generate=False))
                self.faces["npc"] = (y + 1, 1, ch_h - (4 if fighting else 3), port_w - 2)
                if fighting:  # HP bar along the bottom of the portrait
                    hp = f" {max(0, fc['hp'])}/{fc['max_hp']}"
                    self.put(y + ch_h - 3, 2, "HP", self.pairs["combat"] | curses.A_BOLD)
                    self.bar(y + ch_h - 3, 5, max(0, fc["hp"]), fc["max_hp"], port_w - 7 - len(hp), ("bar_g", "bar_y", "bar_r"))
                    self.put(y + ch_h - 3, port_w - 2 - len(hp), hp, curses.A_BOLD)
                self.put(y + ch_h - 2, 2, f"{engine.attitude_label(fc['attitude'])} {fc['attitude']:+d}"
                         + ("" if fc["alive"] else "  (dead)"), self.attr(f"npc:{fc['attitude']}"))
            dw = W - 2 * port_w  # dialogue between the portrait and the position box
            self.box(y, port_w, ch_h, dw, "Dialogue" + (f" with {st['talking']}" if st["talking"] else "")
                     + (f" (scrolled {self.scroll['dlg']})" if self.scroll["dlg"] else ""), act("dlg"))
            self.log_in(y + 1, port_w + 2, ch_h - 2, dw - 4, self.dlg, "dlg")
            self.positions_panel(y, W - port_w, ch_h, port_w, st)

            # [6] inventory grid (after /inventory) or prompt history
            y += ch_h
            if self.show_inv and small:  # no room for the grid: a wrapped list
                self.box(y, 0, grid_h, W, "Inventory  (/explain {code} for details)", self.pairs["good"])
                text = "   ".join(f"{c} " + (f"{q}x " if q > 1 else "") + n for n, q, c in st["inventory"]) or "- empty -"
                for j, ln in enumerate(textwrap.wrap(text, W - 4)[: grid_h - 2]):
                    self.put(y + 1 + j, 2, ln, bold)
            elif self.show_inv:
                self.put(y, 2, " Inventory  (/explain {code} for details) ", self.pairs["good"] | bold)
                cw = W // GRID_COLS
                for i in range(GRID_COLS * GRID_ROWS):
                    r, c = divmod(i, GRID_COLS)
                    cx, cy = c * cw, y + 1 + r * 4
                    filled = i < len(st["inventory"])
                    self.box(cy, cx, 4, cw, st["inventory"][i][2] if filled else "")  # the item's {code}, as /explain takes it
                    if filled:
                        name, qty, _ = st["inventory"][i]
                        label = (f"{qty}x " if qty > 1 else "") + name
                        for j, ln in enumerate(textwrap.wrap(label, cw - 2)[:2]):
                            self.put(cy + 1 + j, cx + 1, ln, bold)
            else:
                self.box(y, 0, grid_h, W, "Game Logs", act("sys"))
                self.log_in(y + 1, 2, grid_h - 2, W - 4, self.sys, "sys")

            # [7-11] hands and belt
            y += grid_h
            bw = W // 5
            if small:  # one line: time, hands, belt, effects
                first = lambda v: (v or "-").split("\n")[0]
                bits = [f"{st['clock'].rpartition(' ')[2]} {st['period']}", f"L: {first(st['left'])}", f"R: {first(st['right'])}",
                        "Belt: " + ", ".join(first(b) for b in st["belt"])] + ([f"Fx: {', '.join(st['effects'])}"] if st["effects"] else [])
                self.put(y, 1, "  |  ".join(bits)[: W - 2], self.pairs["map"])
            for i, (title, val) in enumerate([] if small else [("Left hand", st["left"]), ("Right hand", st["right"])]
                                             + [(f"Belt {n + 1}", b) for n, b in enumerate(st["belt"])]):
                self.box(y, i * bw, hands_h, bw - 1, title)
                for j, ln in enumerate((val or "- empty -").split("\n")[: hands_h - 2]):
                    self.put(y + 1 + j, i * bw + 2, ln[: bw - 4], bold if j == 0 and val else self.pairs["dim"])

        # [12] input
        y += hands_h
        self.box(y, 0, input_h, W, "Action" if small or phone else "Action  (<command> <prompt>, e.g /help)", self.pairs["you"])
        prompt = f"[{st['talking']}] > " if st["talking"] else "> "
        if waiting:
            self.put(y + 1, 2, waiting, self.pairs["dim"] | curses.A_BLINK)
        else:
            self.put(y + 1, 2, prompt + (self.buf + (self.pending or ""))[-(W - len(prompt) - 6):], bold)
            if self.hint:
                self.put(y + 1, 4 + len(prompt) + len(self.buf), self.hint, self.pairs["dim"])
                self.cursor(y + 1, min(W - 2, 2 + len(prompt) + len(self.buf)))
        if self.overlay:
            self.imgs = []  # images under the overlay would paint on top of it
            self.draw_overlay(H, W)
        self.flush_images()

    def draw_overlay(self, H, W):
        ov = self.overlay
        if ov["kind"] == "full":  # /map, /scene: whole screen
            for yy in range(H):
                self.put(yy, 0, " " * (W - 1))
            self.box(0, 0, H, W, ov["title"], self.pairs["good"])
            self.art_in(1, 1, H - 4, W - 2, ov["art"])
            if "pages" in ov:  # map: search line, or the open-page / find-place question
                if ov.get("ask"):
                    self.put(H - 3, 2, "   ".join(f"{n}. {o}" for n, (o, _) in enumerate(ov["ask"], 1)), self.pairs["good"] | curses.A_BOLD)
                    self.put(H - 2, 2, f"Press 1-{len(ov['ask'])}   Esc cancel", self.pairs["dim"])
                else:
                    self.put(H - 3, 2, f"Find: {ov.get('query', '')}_", curses.A_BOLD)
                    if ov.get("msg"):
                        self.put(H - 3, 10 + len(ov.get("query", "")), ov["msg"], self.pairs["err"])
                    self.put(H - 2, 2, "Type a place name or code + Enter to find it   "
                             + ("Left/Right other pages   " if ov["pages"] > 1 else "") + "Esc close", self.pairs["dim"])
                return
            if ov.get("caption"):
                self.put(H - 3, 2, ov["caption"], self.pairs["good"] | curses.A_BOLD)
            self.put(H - 2, 2, "Press any key to close", self.pairs["dim"])
            return
        lines = ov["lines"]  # /help: centred window, scrollable
        ww = min(W - 4, max(len(t) for t, _ in lines) + 4)
        wh = min(H - 2, len(lines) + 3)
        vis = wh - 3
        self.ov_scroll = max(0, min(self.ov_scroll, len(lines) - vis))
        wy, wx = (H - wh) // 2, (W - ww) // 2
        for yy in range(wh):
            self.put(wy + yy, wx, " " * ww)
        self.box(wy, wx, wh, ww, ov["title"], self.pairs["good"])
        for i, (t, st) in enumerate(lines[self.ov_scroll: self.ov_scroll + vis]):
            self.put(wy + 1 + i, wx + 2, t[: ww - 4], self.attr(st) | (curses.A_BOLD if t.startswith("/") else 0))
        more = "  Up/Down to scroll" if len(lines) > vis else ""
        self.put(wy + wh - 2, wx + 2, f"Any other key closes{more}"[: ww - 4], self.pairs["dim"])

    def wait(self, fn, label):
        """Run fn on a worker thread; animate the input line and let Esc cancel a Claude Code call.
        Only the input line is redrawn meanwhile, so the UI never reads game state the worker is changing."""
        res = {}
        t = threading.Thread(target=lambda: res.update(v=fn()), daemon=True)
        self.draw(waiting=label)
        t.start()
        H, W = self.s.getmaxyx()
        self.s.timeout(150)
        start, spin = time.time(), 0
        while t.is_alive():
            spin += 1
            self.put(H - 2, 2, f"{SPIN[spin % 4]} {label} {int(time.time() - start)}s   (Esc to cancel)".ljust(W - 4), self.pairs["dim"])
            self.s.refresh()
            try:
                if self.s.get_wch() == "\x1b" and self.g.llm and hasattr(self.g.llm, "cancel"):
                    self.g.llm.cancel()
            except curses.error:
                pass
        self.s.timeout(-1)
        return res.get("v")

    def toggle_voice(self):
        v = self.voice
        v.on = not v.on
        cfg = load_cfg()
        cfg["voice"] = v.on
        save_cfg(cfg)
        msg = ("Voice off." if not v.on else "Voice on (eSpeak NG)." if v.exe
               else "Voice on, but eSpeak NG isn't installed: "
               + ("pkg install espeak pulseaudio" if "com.termux" in os.environ.get("PREFIX", "") else "sudo apt install espeak-ng"))
        v.stop()
        self.sys = (self.sys + [("» /voice", "you"), (msg, "good" if v.exe or not v.on else "err")])[-400:]
        self.type_out([("sys", len(self.sys) - 1)])

    def speak(self, out, scene_changed):
        """The DM's story lines always (place descriptions only when the scene or its people changed), then the
        characters' lines; never the player's."""
        g, clips = self.g, []
        dm = ("narr", "react") + (("place", "event") if scene_changed else ())
        clips += [(voice.clean(t), voice.DM_VOICE) for t, s in out if s in dm]
        names = sorted(((c["name"], cid) for cid, c in g.chars.items() if cid != "player"), key=lambda x: -len(x[0]))
        for t, s in out:
            if not s.startswith("npc:"):
                continue
            t = re.sub(r"\s+:", ":", voice.TOKEN.sub("", t), count=1)  # "Wick (WIC): ..." - lines are cited before we see them
            cid = next((cid for n, cid in names if t.startswith(n + ":")), None)
            if cid:
                if cid not in self.voices:  # summons and other newcomers
                    self.voices = voice.assign(g.chars)
                clips.append((voice.clean(t.split(":", 1)[1]), self.voices[cid]))
        self.voice.play([c for c in clips if c[0]])

    def run(self, cmd):
        self.voice.stop()  # a new prompt cuts the last one's audio
        if cmd.strip().lower() == "/voice":
            return self.toggle_voice()
        before = dice.COUNT
        scene = (self.g.loc_id(), frozenset(self.g.here()))
        hp = lambda ids=None: (self.g.player["hp"], {c: self.g.chars[c]["hp"] for c in (ids if ids is not None else (self.g.combat or {}).get("dist", {}))})
        hp_before = hp()
        out = self.wait(lambda: self.g.handle(cmd), "thinking...") if self.g.llm else self.g.handle(cmd)
        out = [(self.g.cite(t) if s != "map" else t, s) for t, s in out or []]
        if self.voice.on:
            self.speak(out, scene != (self.g.loc_id(), frozenset(self.g.here())))
        n = min(dice.COUNT - before, len(dice.ROLLS))
        new = dice.ROLLS[-n:] if n else []
        word = cmd.lstrip("/").split(" ")[0].lower()
        # only a real command opens the grid ("i want to..." said to an NPC must not)
        self.show_inv = (cmd.startswith("/") or " " not in cmd) and word in ("inventory", "inv", "i", "explain")
        if self.show_inv and word != "explain":
            out = [m for m in out if m[1] == "err"]  # the grid shows the items; don't leave a text copy in the log
        last = next((t for t, st in reversed(self.dm) if st == "place"), None)
        # nothing changed (a repeat /look, or the /look every start runs): don't describe the same place again
        out = [m for m in out if not (m[1] == "place" and m[0] == last)]
        self.scroll = {"dm": 0, "dlg": 0, "sys": 0}
        self.overlay, self.ov_scroll = self.g.overlay, 0
        self.sys.append((f"» {cmd}", "you"))
        if new:  # the dice tumble in the game log first; the results print after it lands
            self.roll_dice(new)
        self.dm = (self.dm + [m for m in out if pane_of(m[1]) == "dm"])[-400:]
        self.dlg = (self.dlg + [m for m in out if pane_of(m[1]) == "dlg"])[-400:]
        self.sys = (self.sys + [m for m in out if pane_of(m[1]) == "sys"])[-400:]
        if not self.overlay:
            pos = {k: len(getattr(self, k)) - sum(1 for m in out if pane_of(m[1]) == k) for k in ("dm", "dlg", "sys")}
            items = []
            for m in out:  # in the order the game said them
                k = pane_of(m[1])
                items.append((k, pos[k]))
                pos[k] += 1
            self.type_out(items)
        if not self.overlay:
            self.combat_hits(hp_before, hp(hp_before[1]))  # same foes as before: one may have died and ended the fight

    def combat_hits(self, before, after):
        """Shake the portrait of whoever took damage: yours if you were hurt, the enemy's if any foe was (allies: none)."""
        hurt = ["you"] * (after[0] < before[0]) + ["npc"] * any(after[1].get(c, h) < h for c, h in before[1].items())
        for key in hurt:
            self.draw()
            self.shake(key)
        return hurt

    def shake(self, key):
        """Jiggle one portrait sideways a few times, kept inside its box."""
        r = self.faces.get(key)
        img = r and next((i for i in self.imgs if r[0] <= i[0] < r[0] + r[2] and r[1] <= i[1] < r[1] + r[3]), None)
        if not img:
            return
        ry, rx, rh, rw = r
        top, left, path, rows, _ = img
        for dx in (2, -2, 2, -1, 1, 0):
            nl = left + dx
            cut = [row[max(0, rx - nl): max(0, rx + rw - nl)] for row in rows]
            self.paint_imgs([(top, max(nl, rx), path, cut, ())], clear=[(ry, rx, rh, rw)])
            time.sleep(0.045)

    def type_out(self, items, redraw=True):
        """Reveal the given log lines [(pane, index)] character by character, like typing. Any key shows the rest at once
        (and still counts as input)."""
        if not items:
            return
        full = {ki: getattr(self, ki[0])[ki[1]] for ki in items}
        for k, i in items:
            getattr(self, k)[i] = ("", full[(k, i)][1])
        if redraw:
            self.draw()
        self.s.timeout(0)
        skip = False
        for k, i in items:
            text, style = full[(k, i)]
            if not skip and k in self.rects:
                for n in range(1, len(text) + 1, 1 if style != "map" else 8):
                    getattr(self, k)[i] = (text[:n], style)
                    self.paint_log(k)
                    time.sleep(TYPE_DELAY)
                    try:
                        ch = self.s.get_wch()
                        curses.unget_wch(ch)
                        skip = True
                        break
                    except curses.error:
                        pass
            getattr(self, k)[i] = (text, style)
            self.paint_log(k)
        self.s.timeout(-1)

    def paint_log(self, key):
        """Repaint one log box's text only (images elsewhere on screen are left alone)."""
        if key not in self.rects:
            return
        y, x, h, w = self.rects[key]
        for r in range(h):
            self.put(y + r, x, " " * w)
        is_die = lambda im: str(im[2]).startswith(str(DICE)) and y <= im[0] < y + h
        old = [im for im in self.imgs if is_die(im)]
        self.imgs = [im for im in self.imgs if not is_die(im)]  # log_in puts back the ones still in view
        self.log_in(y, x, h, w, getattr(self, key), key)
        new = [im for im in self.imgs if is_die(im)]
        if [im[:3] for im in old] == [im[:3] for im in new]:
            self.s.refresh()
            return
        # a die moved or changed frame: blank its old cells first (curses thinks they're already blank), let curses write
        # the text, then paint the dice - no full-screen repaint, so the log never flashes empty
        gone = [(t, l, len(r), len(r[0]) if r else 0) for t, l, p, r, _ in old if (t, l) not in [im[:2] for im in new]]
        self.paint_imgs([], gone)
        self.s.refresh()
        self.paint_imgs(new)
        self.last_imgs = [(t, l, len(r), len(r[0]) if r else 0) for t, l, _, r, _ in self.imgs]

    def loop(self):
        curses.curs_set(1)
        curses.raw()  # so Ctrl+Q reaches us instead of the terminal's flow control
        self.s.clearok(True)  # wipe any setup-screen pictures
        self.s.keypad(True)
        if not self.dm:
            sc = self.g.state["scenario"]
            self.dm += [("Welcome to the Vale of Vellmoor. Type /help for commands.", "good"),
                        (self.g.cite(sc["background"]), "narr"), (self.g.cite("Mission: " + sc["mission"]), "sys")]
            self.type_out([("dm", i) for i in range(len(self.dm))])
        self.run("/look")
        while True:
            self.draw()
            try:
                ch = self.s.get_wch()
            except KeyboardInterrupt:
                break
            except curses.error:
                continue
            if self.overlay and "pages" in self.overlay:  # map screen: type to search, Left/Right pages, Esc closes
                self.map_key(ch)
                continue
            if self.overlay:
                if ch == curses.KEY_UP:
                    self.ov_scroll -= 1
                elif ch in (curses.KEY_DOWN, curses.KEY_NPAGE):
                    self.ov_scroll += 1 if ch == curses.KEY_DOWN else 10
                elif ch == curses.KEY_PPAGE:
                    self.ov_scroll -= 10
                elif ch != curses.KEY_RESIZE:
                    self.overlay = None
                continue
            if self.scroll_mode and ch in (curses.KEY_UP, curses.KEY_DOWN):
                k = self.scroll_mode
                self.scroll[k] = max(0, self.scroll[k] + (1 if ch == curses.KEY_UP else -1))
                self.pending = None  # the D/N/G was a scroll prefix, not typing
                continue
            self.buf += self.pending or ""
            self.pending = self.scroll_mode = None
            if isinstance(ch, str) and ch.lower() in SCROLL_KEYS:
                self.pending, self.scroll_mode = ch, SCROLL_KEYS[ch.lower()]
                continue
            if ch == "\x03":  # Ctrl+C in raw mode
                break
            if ch == "\x11":  # Ctrl+Q
                self.overlay, self.ov_scroll = self.g.quest_window(), 0
                continue
            if ch == "\t":
                self.buf, self.hint, self.cycle = complete(self.buf, self.cycle, self.g)
                continue
            self.hint, self.cycle = "", None
            if ch in ("\n", "\r", curses.KEY_ENTER):
                cmd, self.buf = self.buf.strip(), ""
                if not cmd:
                    continue
                self.hist.append(cmd)
                self.hpos = len(self.hist)
                if cmd.lstrip("/").lower() in ("quit", "exit", "q"):
                    break
                self.run(cmd)
                if self.g.state.get("dead"):
                    self.draw()
                    self.s.get_wch()
                    break
            elif ch in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                self.buf = self.buf[:-1]
            elif ch == curses.KEY_BTAB:  # Shift+Tab
                self.pane = "dlg" if self.pane == "dm" else "dm"
            elif ch == curses.KEY_PPAGE:
                self.scroll[self.pane] += 5
            elif ch == curses.KEY_NPAGE:
                self.scroll[self.pane] = max(0, self.scroll[self.pane] - 5)
            elif ch == curses.KEY_UP and self.hist:
                self.hpos = max(0, self.hpos - 1)
                self.buf = self.hist[self.hpos]
            elif ch == curses.KEY_DOWN and self.hist:
                self.hpos = min(len(self.hist), self.hpos + 1)
                self.buf = self.hist[self.hpos] if self.hpos < len(self.hist) else ""
            elif isinstance(ch, str) and ch.isprintable():
                self.buf += ch
        self.g.save()

class SetupUI(TUI):
    """Boxed menus and text prompts for the start-up flow, sharing the game's drawing helpers and image painter."""
    def __init__(self, scr):
        self.s, self.msgs, self.scroll, self.rects = scr, [], {"msgs": 0}, {}
        self.init_colors()
        curses.curs_set(0)
        self.s.keypad(True)

    def frame(self, step, question):
        """Outer box + question line + message box; returns (top, height) of the free area."""
        self.s.erase()
        self.imgs = []
        H, W = self.s.getmaxyx()
        self.box(0, 0, H, W, f"VELLMOOR  -  {step}", self.pairs["good"])
        self.put(1, 2, question, self.pairs["you"] | curses.A_BOLD)
        mh = 5
        self.box(H - mh - 1, 1, mh, W - 2, "Messages")
        self.log_in(H - mh, 3, mh - 2, W - 6, self.msgs, "msgs")
        return 3, H - mh - 4

    def say(self, text, style="sys"):
        self.msgs.append((text, style))
        self.frame("Working", "Please wait...")
        self.flush_images()
        self.type_out([("msgs", len(self.msgs) - 1)], redraw=False)

    def menu(self, step, question, options, previews=None):
        """Arrow keys / number keys + Enter. previews[i] = {"image": path or None, "lines": [(text, style)]}."""
        sel, top = 0, 0
        while True:
            y0, h = self.frame(step, question)
            H, W = self.s.getmaxyx()
            lw = min(max(24, max(len(o) for o in options) + 8), W // 3) if previews else W - 4
            rows = h - 2
            top = min(max(top, sel - rows + 1), sel)
            more = f" {top + 1}-{min(len(options), top + rows)}/{len(options)} ↕" if len(options) > rows else f" ({len(options)})"
            self.box(y0, 2, h, lw, "Choose" + more)
            for i, o in enumerate(options[top: top + rows]):
                n = top + i
                label = f" {n + 1:>2}. {o}"[: lw - 3].ljust(lw - 3)
                self.put(y0 + 1 + i, 3, label, (self.pairs["good"] | curses.A_REVERSE | curses.A_BOLD) if n == sel else 0)
            if previews:
                pv, px, pw = previews[sel], 2 + lw + 1, W - lw - 5
                self.box(y0, px, h, pw, options[sel][: pw - 6])
                lines = [(ln, st) for text, st in pv.get("lines", []) for ln in textwrap.wrap(text, pw - 4) or [""]]
                img_h = h - 3 - len(lines) if pv.get("image") else 0
                if img_h >= 6:
                    self.image_in(y0 + 1, px + 1, img_h, pw - 2, pv["image"])
                ty = y0 + 1 + (img_h + 1 if img_h >= 6 else 0)
                for i, (ln, st) in enumerate(lines[: y0 + h - 1 - ty]):
                    self.put(ty + i, px + 2, ln, self.attr(st) | (curses.A_BOLD if i == 0 else 0))
            self.put(H - 1, 3, " Up/Down choose   Enter select   1-9 jump ", self.pairs["dim"])
            self.flush_images()
            ch = self.s.get_wch()
            if ch == curses.KEY_UP:
                sel = (sel - 1) % len(options)
            elif ch == curses.KEY_DOWN:
                sel = (sel + 1) % len(options)
            elif ch in ("\n", "\r", curses.KEY_ENTER):
                return sel
            elif isinstance(ch, str) and ch.isdigit() and 1 <= int(ch) <= len(options):
                sel = int(ch) - 1

    def ask(self, step, question, default="", secret=False):
        buf = ""
        curses.curs_set(1)
        while True:
            y0, _ = self.frame(step, question)
            H, W = self.s.getmaxyx()
            self.box(y0, 2, 3, W - 4, "Type, then Enter" + (f"  (empty = {default})" if default else ""))
            shown = ("*" * len(buf)) if secret else buf
            self.put(y0 + 1, 4, "> " + shown[-(W - 12):], curses.A_BOLD)
            self.cursor(y0 + 1, min(W - 3, 6 + len(shown[-(W - 12):])))
            self.flush_images()
            ch = self.s.get_wch()
            if ch in ("\n", "\r", curses.KEY_ENTER):
                curses.curs_set(0)
                return buf.strip() or default
            if ch in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                buf = buf[:-1]
            elif isinstance(ch, str) and ch.isprintable():
                buf += ch


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nBye.")
