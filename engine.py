"""Game engine: world/save files, D&D 5e-lite rules, combat, NPC dialogue + memory. No UI code here.

Save folder layout:
  save.json                      run state (scenario, clock, flags, log)
  world.json                     LIVE world: locations, connections, who/what is where, special objects (updated every save)
  world_start.json               the same, as it was when this run started (never changed)
  characters/<id>/character.json one sheet per character (player, npcs, monsters)
  characters/<id>/memory/characters/<other_id>/*.md   memories about another character
  characters/<id>/memory/locations/<location_id>/*.md memories about a place
"""
import json
import math
import random
import re
import shutil
from pathlib import Path

from dice import d20, double_dice, roll
from enchant import BERSERK_OK, ItemEffects
from refs import References
import layout
import voice
from spells import PREPARED, XP_LEVELS, Spellcasting, kill_xp

HERE = Path(__file__).parent
SEED = HERE / "data" / "seed.json"
PORTRAITS = json.loads((HERE / "data" / "portraits.json").read_text())  # map + character images (never touched by new game)


def map_page(name):
    """(page index, label) of the map page that shows this place; (0, None) when no page labels it."""
    name = name.removeprefix("The ")
    return next(((i, l) for i, m in enumerate(PORTRAITS.get("maps", [])) for l in m["labels"] if l[0] == name), (0, None))
MARK = "vellmoor-save"
DEFAULTS = {"level": 1, "speed": 30, "inventory": [], "attacks": [],
            "equipped": {"main_hand": None, "off_hand": None, "armor": None, "belt": []}, "attitude": 0,
            "talkable": True, "aggressive": False, "alive": True, "greeting": "...", "hostile_line": "Leave.", "fixed": {}}
BELT_SLOTS = 3
# townsfolk: info only, never quests
LOCAL_RULE = ("- You are a LOCAL with no part in any quest: never ask the player for help or give them tasks, and never use [quest].\n"
              "  Answer questions about this place, its past and its people from YOUR MEMORIES; gossip as your temperament allows,\n"
              "  and say plainly when you don't know.")
# the player asked for something (then handing it over needs persuasion; a freely offered gift doesn't)
ASK_RE = re.compile(r"\b(give|hand|lend|spare|sell|can i (have|get)|could i (have|get)|may i have|let me have|i want|i need)\b", re.I)
# shortcut: keyword lists, so an unusual threat or plea is missed; upgrade to an LLM intent check if players hit that
PERSUADE_RE = re.compile(ASK_RE.pattern[:-3] + r"|come with me|follow me|join me|go to|convince|persuade|trust me|please|help me)\b", re.I)
THREAT_RE = re.compile(r"\b(or else|or i('ll| will)|i('ll| will) (kill|hurt|gut|stab|cut|burn|break|end|beat|make you)|"
                       r"(kill|hurt|gut|stab|cut|burn|beat|break|strangle) you|you('ll| will) (regret|die|pay|bleed|suffer)|"
                       r"threaten|intimidate|last chance|before i (kill|hurt|cut|break|lose)|don'?t make me)\b", re.I)
# a reply that sounds like a request: worth checking for a forgotten [quest] tag
REQUEST_RE = re.compile(r"\b(find|bring|fetch|deliver|retrieve|recover|return|go to|seek|speak (to|with)|talk to|kill|slay|"
                        r"deal with|fulfil+|help me|i need you|would you|could you|will you|you must)\b", re.I)
QUEST_GOLD = 100  # most gold one quest can pay
# pictures for characters nobody picked one for (summons, new arrivals): matched to their kind
STAND_INS = {
    "female": ["character-images/NPC/Gemini_Generated_Image_56d7704ed9574e23(2).png"],
    "male": ["character-images/NPC/Gemini_Generated_Image_56d7704ed9574e23(3).png"],
    "child": ["character-images/NPC/Gemini_Generated_Image_56d7704ed9574e23(8).png"],
    "monster": [f"character-images/monsters/Gemini_Generated_Image_{n}.png" for n in
                ("f1ff5fc36323b9f9(9)", "d99f455b66d5af8d(6)", "d99f455b66d5af8d(2)", "f1ff5fc36323b9f9(8)")],
}
FALLBACK_ART = {  # offline stand-ins; coloured by character type in the UI
    "dm": "      _.-^^-._\n    .'  ____  '.\n   /  .' __ '.  \\\n  |  /  (oo)  \\  |\n  |  |  _\\/_  |  |\n   \\  \\ \\__/ /  /\n    '. '----' .'\n   /  '-.__.-'  \\\n  /~~~~|~~~~|~~~~\\",
    "npc": "     .-\"\"\"-.\n    /  _ _  \\\n   |  (o)(o) |\n   |    ^    |\n    \\  '-'  /\n   .-'-----'-.\n  /  |     |  \\",
    "monster": "    /\\_  _/\\\n   / ** \\/ ** \\\n  (  >  ..  <  )\n   \\ VVVVVVVV /\n    \\ ^^^^^^ /\n   /|        |\\\n  /_|  /\\/\\  |_\\",
}
ART_SYSTEM = ("You are a master ASCII artist. Reply with exactly two ``` code blocks and nothing else. Block 1: the picture. "
              "Block 2: a colour grid of the SAME rows and columns, one colour code per character of the picture: "
              "r=red g=green b=blue y=yellow m=magenta c=cyan w=white k=dark grey o=orange n=brown p=pink s=skin; "
              "a space where the picture is blank. Make the picture rich and detailed: use shading characters "
              "(. ' ` : ; - ~ = + * # % @ / \\ | _ ( ) [ ] ^ v o O 0 8) and use many colours. "
              "ABSOLUTELY NO TEXT: no words, letters forming words, labels, names, captions, titles or signatures.")


ART_SYSTEM_PLAIN = ("You are a master ASCII artist. Reply with exactly one ``` code block containing the picture and nothing else. "
                    "Make it rich and detailed, filling the whole requested size: use ~ for water and mist, , ; \" ' for grass and "
                    "foliage, ^ / \\ for mountains and roofs, | - + _ for wood and walls, = for roads, * for fire and stars, "
                    "o 0 O 8 for lights and eyes, # for stone, @ for figures, . : ` for shadow. "
                    "ABSOLUTELY NO TEXT: no words, letters forming words, labels, names, captions, titles or signatures.")


def strip_words(row):
    """Blank out anything that reads like a word (3+ letters with 3+ distinct ones); keeps textures like 'www' or 'VVV'."""
    return re.sub(r"[A-Za-z]{3,}", lambda m: m.group(0) if len(set(m.group(0).lower())) < 3 else " " * len(m.group(0)), row)


def parse_art(text, w, h):
    """LLM reply -> {"art": str, "colors": str|None} cropped to w x h."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text, re.S)
    rows = (blocks[0] if blocks else text).rstrip("\n").split("\n")[:h]
    art = [strip_words(r.rstrip())[:w] for r in rows]
    colors = None
    if len(blocks) > 1:
        colors = "\n".join(r[:w] for r in blocks[1].rstrip("\n").split("\n")[:h])
    return {"art": "\n".join(art), "colors": colors}


def mod(score):
    return (score - 10) // 2


def read_json(p):
    return json.loads(Path(p).read_text())


def write_json(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(p)  # atomic: a crash never leaves a half-written sheet


def load_seed():
    return read_json(SEED)


def attitude_label(a):
    return "hostile" if a <= -60 else "unfriendly" if a <= -20 else "neutral" if a < 20 else "friendly" if a < 60 else "devoted"


def is_save_dir(d):
    p = Path(d).expanduser() / "save.json"
    return p.exists() and read_json(p).get("game") == MARK


def check_new_game_dir(d):
    """Refuse folders holding files we didn't create, so a new game never deletes the user's data."""
    d = Path(d).expanduser()
    if is_save_dir(d) or not d.exists():
        return None
    if (d / "characters").exists() or (d / "world.json").exists():
        return "That folder already has a 'characters' folder or world.json that this game did not create. Pick another folder."
    return None


def new_character(d, cid, src, seed):
    """Write one seed character (sheet + starting memories) into save folder d."""
    ch = {**json.loads(json.dumps(DEFAULTS)), **json.loads(json.dumps(src)), "id": cid}
    ch.update(class_stats(ch, seed))
    ch["hp"] = ch["max_hp"]
    ch["home"] = src["location"]  # where the seed placed them (old saves rebuild townsfolk whose home moved)
    mems = ch.pop("memories", {})
    write_json(d / "characters" / cid / "character.json", ch)
    write_memories(d, cid, mems, "seed")
    return ch, mems


def build_world(save_dir):
    """New game: wipe this game's files in save_dir and write the starting world from the seed."""
    d = Path(save_dir).expanduser()
    err = check_new_game_dir(d)
    if err:
        raise ValueError(err)
    if is_save_dir(d):  # place memories (fight summaries) are ours only in a folder we made
        shutil.rmtree(d / "locations", ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(d / "characters", ignore_errors=True)
    for f in ("world.json", "world_start.json", "save.json", "relationships.json"):
        (d / f).unlink(missing_ok=True)
    seed = load_seed()
    locs = {lid: {**loc, "characters": [], "starting_memories": {}} for lid, loc in seed["locations"].items()}
    for cid, src in seed["characters"].items():
        ch, mems = new_character(d, cid, src, seed)
        locs[ch["location"]]["characters"].append(cid)
        locs[ch["location"]]["starting_memories"][cid] = mems
    write_json(d / "world.json", {"world": seed["world"], "locations": locs})
    write_json(d / "relationships.json", base_relationships(seed))
    write_json(d / "save.json", {"game": MARK, "started": False})


def base_relationships(seed):
    """relationships.json: how every NPC feels about the player, and how related NPCs feel about each other."""
    return {"player": {cid: c.get("attitude", 0) for cid, c in seed["characters"].items()},
            "npcs": json.loads(json.dumps(seed.get("relationships", {})))}


SPECIAL = ("read", "use_at", "use_text")  # an item with any of these (or a quest item) is a tracked world object


def is_object(item):
    return item.get("type") == "quest" or any(k in item for k in SPECIAL)


def class_stats(ch, seed):
    """Combat stats for an NPC with a fixed combat_class + level, by the same 5e rules as the player:
    HP from hit die + CON, AC from the armour it carries (or 10 + DEX, + the class's unarmored defense), attacks from the weapons it carries
    (STR, or DEX for finesse/ranged; + proficiency if the class knows the weapon) and the class's cantrips.
    Monsters have no combat_class and keep their stat block."""
    fx = ch.get("fixed", {})
    cls = seed["classes"].get(fx.get("combat_class"))
    if not cls:
        return {}
    lvl, ab = fx.get("level", 1), ch["abilities"]
    prof, con, dex = 2 + (lvl - 1) // 4, mod(ab["con"]), mod(ab["dex"])
    hd = cls["hit_die"]
    hp = max(1, hd + con + (lvl - 1) * max(1, hd // 2 + 1 + con))
    items = seed["items"]
    carried = [items.get(e["id"], {}) for e in ch.get("inventory", [])]
    arm = max((it for it in carried if it.get("type") == "armor"), key=lambda it: it["ac"], default=None)  # worn = best carried
    un = cls.get("unarmored")
    ac = (arm["ac"] + min(dex, arm.get("dex_cap", 99)) if arm else 10 + dex + (mod(ab[un]) if un else 0)) \
        + (2 if any(it.get("type") == "shield" for it in carried) else 0)
    attacks = []
    for e in ch.get("inventory", []):
        it = items.get(e["id"], {})
        if it.get("type") != "weapon":
            continue
        props = it.get("props", [])
        m = max(mod(ab["str"]), dex) if "finesse" in props else dex if "ranged" in props else mod(ab["str"])
        attacks.append({"name": it["name"], "to_hit": m + (prof if it["category"] in cls["weapon_prof"] else 0),
                        "damage": f"{it['damage']}{m:+d}", "range": it.get("range", 5), "long": it.get("long", it.get("range", 5))})
    cm = mod(ab[cls["cast_ability"]]) if cls["cast_ability"] else 0
    for sid in cls["spells"]:  # damaging cantrips become attacks (levelled spells: shortcut, NPCs don't spend slots)
        sp = seed["spells"][sid]
        tab = sp.get("damage_at_character_level")
        if sp["level"] or not tab:
            continue
        dmg = tab[str(max(int(k) for k in tab if int(k) <= lvl))].replace(" ", "")
        rng = max(5, sp["range"])
        if sp.get("attack"):
            attacks.append({"name": sp["name"], "to_hit": prof + cm, "damage": dmg, "range": rng, "long": rng})
        elif sp.get("save"):
            attacks.append({"name": sp["name"], "save": sp["save"], "dc": 8 + prof + cm, "damage": dmg, "range": rng, "long": rng})
    if not attacks:
        attacks.append({"name": "Unarmed Strike", "to_hit": mod(ab["str"]) + prof, "damage": f"1{mod(ab['str']):+d}", "range": 5})
    attacks.sort(key=lambda a: a.get("range", 5) > 5)  # melee first, like the hand-made stat blocks
    return {"ac": ac, "max_hp": hp, "proficiency": prof, "level": lvl, "attacks": attacks, "class_stats": fx["combat_class"]}


def write_memories(d, cid, mems, tag):
    base = Path(d) / "characters" / cid / "memory"
    for cat in ("characters", "locations"):
        (base / cat).mkdir(parents=True, exist_ok=True)
        for key, texts in mems.get(cat, {}).items():
            folder = base / cat / key
            folder.mkdir(parents=True, exist_ok=True)
            n = len(list(folder.glob("*.md")))
            for i, t in enumerate(texts, n + 1):
                (folder / f"{tag}_{i:04d}.md").write_text(t + "\n")


def write_place_memory(d, loc_id, text):
    folder = Path(d) / "locations" / loc_id / "memory"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"play_{len(list(folder.glob('*.md'))) + 1:04d}.md").write_text(text + "\n")


def read_place_memory(d, loc_id, limit=8):
    folder = Path(d) / "locations" / loc_id / "memory"
    return [f.read_text().strip() for f in sorted(folder.glob("*.md"))[-limit:]] if folder.exists() else []


def create_player(name, race_id, class_id, scores):
    """scores: six numbers; assigned highest-first by the class's ability priority, then racial bonus."""
    seed = load_seed()
    r, c = seed["races"][race_id], seed["classes"][class_id]
    ab = dict(zip(c["priority"], sorted(scores, reverse=True)))
    for a, b in r["bonus"].items():
        ab[a] += b
    hp = max(1, c["hit_die"] + mod(ab["con"]))
    return {**json.loads(json.dumps(DEFAULTS)), "id": "player", "name": name, "kind": "player",
            "race": r["name"], "class": c["name"], "race_id": race_id, "class_id": class_id,
            "abilities": {a: ab[a] for a in ("str", "dex", "con", "int", "wis", "cha")},
            "max_hp": hp, "hp": hp, "speed": r["speed"] + c.get("speed_bonus", 0),
            "xp": 0, "slots": list(seed["progression"][class_id]["slots"][0]), "effects": [], "temp_hp": 0, "hit_dice": 1,
            "conc": None, "reaction": None,
            "proficiency": 2, "weapon_prof": c["weapon_prof"], "skills": c["skills"], "spells": c["spells"],
            "cast_ability": c["cast_ability"], "inventory": json.loads(json.dumps(c["items"])) + [{"id": "gold", "qty": c["gold"]}],
            "equipped": json.loads(json.dumps(c["equipped"])), "location": None,
            "background": "", "attitude": 100,
            "fixed": {"note": "Set at character creation; never changed by the game or the LLM.",
                      "race": r["name"], "class": c["name"], "base_abilities": sorted(scores, reverse=True)}}


HELP = [
    ("/help", "this list"), ("/look", "describe where you are"), ("/map [page]", "map page with your location (Left/Right: other pages, e.g. building interiors)"),
    ("/scene", "ASCII picture of the scene (drawn by the LLM, changes every time)"),
    ("/go <exit>", "travel (also /move); in combat this flees"),
    ("/flee <exit>", "get past guards blocking you, or out of a fight (they get opportunity attacks)"), ("/who", "who is here and how they feel about you"),
    ("/talk <name> [words]", "start talking; then plain text is speech"), ("/say <words>", "speak to who you're talking to (or /say <name> <words>)"),
    ("/bye", "stop talking"), ("/voice", "read the story aloud with eSpeak NG (toggle)"), ("/explain {code}", "explain an item you carry (its {code} from /inventory, or its name)"),
    ("/quest", "quest log (also /quests, /q, Ctrl+Q)"), ("/read <item|n>", "read writing on something you carry (letters, diaries, engravings)"),
    ("/listen [name]", "overhear two NPCs talking to each other (only if some are)"),
    ("/do <action>", "describe a free-form action for the narrator"),
    ("/inventory", "show numbered inventory slots (also /inv, /i)"), ("/equip <item> [main|off|belt]", "hold or belt an item (in a fight: takes your turn)"),
    ("/unequip <item>", "put item back in the pack"), ("/take <item>", "pick up from the ground"),
    ("/shop [name]", "see what a shopkeeper here sells, with prices"), ("/buy <item> [xN] [from name]", "ask the price, then /yes to buy"),
    ("/sell <item> [xN] [to name]", "get an offer (more gold the better they like you; not if they dislike you), then /yes"),
    ("/drop <item>", "drop an item"), ("/give <item> to <name>", "hand an item over (or /give 10 gold to <name>)"),
    ("/loot <corpse>", "take everything from a dead body"), ("/use <item>", "drink a potion / use an item (also /drink; in a fight only from hands or belt)"),
    ("/search", "Perception check for hidden things"), ("/rest [short]", "long rest (8 h): HP, slots; short (1 h): hit dice, warlock slots"),
    ("/sheet", "your character sheet"), ("/mission", "your scenario and goal"), ("/roll <dice>", "roll dice, e.g. /roll 2d6+3"),
    ("/attack [target]", "weapon attack (starts combat); no name = the focused opponent"),
    ("/focus [name]", "switch the portrait to another opponent (no name = next one)"), ("/cast <spell> [at N] [target]", "cast a spell (at N = higher slot; 'ritual' = no slot, +10 min)"),
    ("/spells [all|N|name]", "your spells and slots; 'all' = what you can learn; a name = full description"),
    ("/learn <spell>", "learn a spell (known casters, as you level) or prepare one (after a long rest); wizards write it in their book first"),
    ("/forget <spell>", "replace a known spell (once per level-up) or unprepare one (after a long rest); never cantrips"),
    ("/copy <scroll>", "wizard: copy a spell scroll into your spellbook (2 h and 50 gp per spell level)"),
    ("/approach <target> [ft]", "combat: move toward a target"), ("/retreat [ft]", "combat: move away from enemies"),
    ("/dash", "combat: double movement (action)"), ("/disengage", "combat: no opportunity attacks (action)"),
    ("/dodge", "combat: attacks against you have disadvantage (ends turn)"), ("/end", "combat: end your turn"),
    ("/save", "save now (the game also saves after every command)"), ("/quit", "save and exit"),
]


class Game(Spellcasting, ItemEffects, References):
    def __init__(self, save_dir, llm=None):
        self.dir = Path(save_dir).expanduser()
        self.llm = llm
        self.seed = load_seed()
        self.items, self.spells = self.seed["items"], self.seed["spells"]
        self.world = read_json(self.dir / "world.json")
        self.locs = self.world["locations"]
        self.chars = {p.parent.name: read_json(p) for p in (self.dir / "characters").glob("*/character.json")}
        rel = self.dir / "relationships.json"
        self.rel = read_json(rel) if rel.exists() else base_relationships(self.seed)
        for cid, a in self.rel["player"].items():
            if cid in self.chars and rel.exists():
                self.chars[cid]["attitude"] = a
        new_locs = [lid for lid in self.seed["locations"] if lid not in self.locs]  # places added after this save began
        for lid in new_locs:
            self.locs[lid] = {**json.loads(json.dumps(self.seed["locations"][lid])), "characters": [], "starting_memories": {}}
        for lid, loc in self.locs.items():
            for ex, e in self.seed["locations"].get(lid, {}).get("exits", {}).items():
                if e["to"] in new_locs:
                    loc["exits"].setdefault(ex, e)
        for cid, src in self.seed["characters"].items():  # townsfolk added, or moved to a new home, after this save began
            if src.get("generic") and self.chars.get(cid, {}).get("home") != src["location"]:
                shutil.rmtree(self.dir / "characters" / cid, ignore_errors=True)  # background locals: start them fresh
                self.chars[cid] = new_character(self.dir, cid, src, self.seed)[0]
                for loc in self.locs.values():
                    loc["characters"] = [c for c in loc.get("characters", []) if c != cid]
                self.locs[src["location"]]["characters"].append(cid)
        self.state = read_json(self.dir / "save.json")
        self.items.update(self.state.get("custom_items", {}))  # things NPCs made up and gave the player
        self.out, self.combat, self.history, self.overlay = [], None, {}, None
        self.talking = self.state.get("talking")
        self.focus = self.talking  # character shown in the portrait/dialogue panes
        self.fixes = self.verify_positions() if self.state.get("started") else []  # shown once by handle()
        for cid, ch in self.chars.items():
            if "gold" in ch:  # old saves: the gold counter becomes coins in the pack
                g = ch.pop("gold")
                if g:
                    self.add_item(ch, "gold", g)
            src = self.seed["characters"].get(cid)
            if src and src.get("fixed", {}).get("combat_class") and ch.get("class_stats") != src["fixed"]["combat_class"]:
                frac = ch["hp"] / ch["max_hp"] if ch.get("max_hp") else 1
                ch["fixed"] = {**ch.get("fixed", {}), **src["fixed"]}
                ch.update(class_stats(ch, self.seed))
                ch["hp"] = round(ch["max_hp"] * frac) if ch["alive"] else 0
            if src and src.get("shop") and not ch.get("shop_stocked") and ch.get("alive"):  # once per old save: shop stock
                for e in src.get("inventory", []):
                    have = next((x["qty"] for x in ch["inventory"] if x["id"] == e["id"]), 0)
                    if e["id"] in src["shop"] and have < e.get("qty", 1):
                        self.add_item(ch, e["id"], e.get("qty", 1) - have)
                ch["shop_stocked"] = True
        self.migrate_player()
        self.spell_rules()
        self.sync_world()

    # ---------- persistence ----------
    @property
    def player(self):
        return self.chars["player"]

    def sync_world(self):
        """Rebuild the live parts of world.json from the game: connections, who is at each location,
        which special objects lie there, and where every special object is now."""
        w = self.world
        w["connections"] = {lid: sorted({e["to"] for e in loc["exits"].values() if not e.get("locked")}) for lid, loc in self.locs.items()}
        objs = {}
        for iid, it in self.items.items():
            if is_object(it):
                objs[iid] = {"name": it["name"], "type": it.get("type", "misc"),
                             **{k: it[k] for k in ("desc", *SPECIAL) if k in it}, "at": []}
        for lid, loc in self.locs.items():
            loc["characters"] = sorted(cid for cid, c in self.chars.items() if c.get("location") == lid and not c.get("travel"))
            loc["objects"] = [e["id"] for e in loc["items"] if e["id"] in objs]
            for e in loc["items"]:
                if e["id"] in objs:
                    objs[e["id"]]["at"].append(f"location:{lid}")
            for e in (loc.get("hidden") or {}).get("items", []):
                if e["id"] in objs:
                    objs[e["id"]]["at"].append(f"hidden:{lid}")
        for cid, c in self.chars.items():
            for e in c["inventory"]:
                if e["id"] in objs:
                    objs[e["id"]]["at"].append(f"character:{cid}")
        w["objects"] = objs
        w["on_the_road"] = {cid: c["travel"] for cid, c in self.chars.items() if c.get("travel")}

    def verify_positions(self):
        """world.json holds the last verified positions; a character.json that disagrees (edited, corrupt,
        or at a place that doesn't exist) is put back where the world says it is."""
        fixed = []
        for lid, loc in self.locs.items():
            for cid in loc.get("characters", []):
                c = self.chars.get(cid)
                if c and c.get("location") != lid and not c.get("travel"):
                    fixed.append(f"{c['name']} was recorded at {loc['name']}, not '{c.get('location')}'; moved back.")
                    c["location"] = lid
        for cid, c in self.chars.items():
            if c.get("location") not in self.locs and cid == "player" and self.state.get("scenario"):
                fixed.append(f"Your location '{c.get('location')}' does not exist; returned to {self.state['scenario']['start']}.")
                c["location"] = self.state["scenario"]["start"]
        return fixed

    def move(self, cid, to):
        """The only way anyone changes location: one step along a connection in world.json."""
        here = self.chars[cid]["location"]
        if to not in self.world.get("connections", {}).get(here, []):
            raise ValueError(f"{self.chars[cid]['name']} can't go from {here} to {to}: not connected.")
        self.chars[cid]["location"] = to
        self.chars[cid]["pos"] = list(self.entry(to, here))
        if cid == "player":
            self.player["prep_open"] = False  # 5e: prepared spells are chosen at the end of a long rest, not on the road
        self.locs[here]["characters"] = [c for c in self.locs[here].get("characters", []) if c != cid]
        self.locs[to].setdefault("characters", []).append(cid)
        name = self.player["name"] if cid == "player" else self.chars[cid]["name"]
        for loc, what in ((here, f"{name} left toward {self.locs[to]['name']}."), (to, f"{name} arrived from {self.locs[here]['name']}.")):
            for wid, w in self.chars.items():  # everyone there sees it (followers leave with the player, so skip them)
                if wid not in ("player", cid) and w["alive"] and w["location"] == loc and not w.get("travel") \
                        and not (cid == "player" and w.get("following")):
                    self.add_memory(wid, "locations", loc, what)
        if cid == "player":
            for fid, f in self.chars.items():
                if f.get("following") and f["alive"] and f["location"] == here and not self.can_leave(fid):
                    self.move(fid, to)
                    f["pos"] = self.near(self.player["pos"], fid)
                    self.say(f"{f['name']} follows you.", "react")

    # ---------- positions inside a place (see layout.py) ----------
    def entry(self, lid, frm):
        """Where someone arriving at lid from frm appears: the seed's entry point (set at import), else worked out."""
        return (self.seed["locations"].get(lid, {}).get("entries", {}).get(frm)
                or layout.entries(lid, self.locs, map_page).get(frm) or [0.5, 0.92])

    def pos(self, cid):
        """[x, y] in the current place: as last placed, else the seed's spot (if still at their seed place), else a default."""
        c, src = self.chars[cid], self.seed["characters"].get(cid, {})
        if not c.get("pos"):
            c["pos"] = list(src["pos"]) if src.get("pos") and src.get("location") == c["location"] else \
                [0.5, 0.5] if cid == "player" else layout.default_pos(cid)
        return c["pos"]

    def near(self, at, cid):
        """The closest free spot 5-10 ft from `at` (nobody else within 4 ft of it): beside whoever cid joins."""
        others = [self.pos(o) for o in self.here(True) + ["player"] if o != cid and self.chars[o]["location"] == self.chars[cid]["location"]]
        for dx, dy in ((5, 0), (-5, 0), (0, 5), (0, -5), (5, 5), (-5, 5), (5, -5), (-5, -5), (10, 0), (-10, 0)):
            spot = [round(min(0.97, max(0.03, at[0] + dx / layout.FT_W)), 3), round(min(0.97, max(0.03, at[1] + dy / layout.FT_H)), 3)]
            if all(abs(spot[0] - o[0]) * layout.FT_W >= 4 or abs(spot[1] - o[1]) * layout.FT_H >= 4 for o in others):
                return spot
        return spot

    def join(self, cid):
        """Talking to cid: you walk over to them, and your party gathers beside you."""
        if self.combat or self.chars[cid]["location"] != self.loc_id():
            return
        self.player["pos"] = self.near(self.pos(cid), "player")
        for fid in self.here(True):
            if self.chars[fid].get("following"):
                self.chars[fid]["pos"] = self.near(self.player["pos"], fid)

    def step_toward(self, a, b, feet):
        """a moved `feet` toward b (negative: away), in place fractions."""
        dx, dy = (b[0] - a[0]) * layout.FT_W, (b[1] - a[1]) * layout.FT_H
        n = math.hypot(dx, dy) or 1
        return [round(min(0.97, max(0.03, a[0] + dx / n * feet / layout.FT_W)), 3),
                round(min(0.97, max(0.03, a[1] + dy / n * feet / layout.FT_H)), 3)]

    def feet_between(self, a, b):
        """Distance between two people here, in 5-ft squares as combat counts it (at least 5)."""
        pa, pb = self.pos(a), self.pos(b)
        return max(5, 5 * round(math.hypot((pa[0] - pb[0]) * layout.FT_W, (pa[1] - pb[1]) * layout.FT_H) / 5))

    def positions(self):
        """Who stands where, for the position box: [(label, x, y, kind)]. In a fight only the combatants, each foe set at
        their combat distance from you (along the line from you to where they stood)."""
        me = self.pos("player")
        if self.combat:
            cb = self.combat
            for i, (cid, d) in enumerate(cb["dist"].items()):
                if not self.chars[cid]["alive"]:
                    continue  # the fallen stay where they fell
                q = self.pos(cid)
                if q == me:  # no direction yet: fan them out
                    q = [me[0] + math.cos(i * 2.4), me[1] + math.sin(i * 2.4)]
                self.chars[cid]["pos"] = self.step_toward(me, q, d)
            who = [(c, "ally") for c in cb["allies"] if self.chars[c]["alive"]] + [(c, "foe") for c in self.foes()] \
                + [(c, "dead") for c in cb["dist"] if not self.chars[c]["alive"]]
        else:
            who = [(c, f"npc:{self.chars[c]['attitude']}") for c in self.here(True)] + [(c, "dead") for c in self.here(False)]
        for cid, kind in who:
            c = self.chars[cid]
            yield f"({c.get('short') or self.seed['characters'].get(cid, {}).get('short') or c['name'][:3].upper()})", *self.pos(cid), kind
        yield "(YOU)", *me, "you"

    def path(self, a, b):
        """Shortest route a -> b over world connections (list of stops after a), or None."""
        prev, todo = {a: None}, [a]
        for here in todo:
            for nxt in self.world["connections"].get(here, []):
                if nxt not in prev:
                    prev[nxt] = here
                    todo.append(nxt)
        if b not in prev or a == b:
            return None
        route = [b]
        while prev[route[-1]] != a:
            route.append(prev[route[-1]])
        return route[::-1]

    def miles(self, a, b):
        return min(e["miles"] for e in self.locs[a]["exits"].values() if e["to"] == b)

    def persuade_need(self, cid):
        """Relationship an NPC needs before it can be persuaded at all: base from its fixed trust (0-10) plus its type's
        extra (seed npc_types). None = can never be persuaded. Fixed data only, never the LLM."""
        fixed = self.seed["characters"].get(cid, {}).get("fixed", {})
        extra = self.seed["npc_types"].get(fixed.get("type", "commoner"), {}).get("extra", 0)
        return None if extra is None else 10 + (10 - fixed.get("values", {}).get("trust", 5)) * 4 + extra

    def persuasion_outcome(self, cid):
        """Decided BEFORE the NPC replies, so the LLM can only say what the rules allow.
        Returns {"ok": bool, "why": text for the LLM, "show": [lines to print if the player asked]}.
        Gate (fixed relationship) -> lockout after a failed roll -> Charisma (Persuasion) roll vs DC."""
        c, p = self.chars[cid], self.player
        need, kind = self.persuade_need(cid), self.seed["characters"].get(cid, {}).get("fixed", {}).get("type", "commoner")
        if need is None or need > 100:
            return {"ok": False, "why": "nothing the player says can make you", "show": [(f"({c['name']} ({kind}) can't be persuaded.)", "dim")]}
        if c["attitude"] < need:
            return {"ok": False, "why": f"you don't trust them enough yet (relationship {c['attitude']:+d}, you need {need:+d})",
                    "show": [(f"({c['name']} ({kind}) won't be persuaded: needs relationship {need:+d}, you have {c['attitude']:+d}.)", "dim")]}
        if self.locked_out(cid, "persuasion"):
            return {"ok": False, "why": "they just failed to convince you",
                    "show": [(f"({c['name']} already refused you; try again in {self.locked_out(cid, 'persuasion')} turn(s).)", "dim")]}
        v = self.seed["characters"].get(cid, {}).get("fixed", {}).get("values", {})
        dc = max(5, 10 + (10 - v.get("trust", 5)) // 2 + v.get("power", 5) // 2 - (c["attitude"] - need) // 20)
        bonus = mod(p["abilities"]["cha"]) + (p["proficiency"] if "persuasion" in p.get("skills", []) else 0)
        nat, txt = d20()
        ok = nat + bonus >= dc
        show = [(f"Persuasion check: {txt}{bonus:+d} = {nat + bonus} vs DC {dc} - {'success' if ok else 'fail'}", "dim")]
        return {"ok": ok, "roll": True, "kind": "persuasion", "dc": dc, "total": nat + bonus,
                "why": "their words win you over" if ok else "their words don't convince you this time",
                "show": show if ok else show + [(f"{c['name']} isn't convinced.", "react")]}

    def intimidation_outcome(self, cid):
        """A threat: Charisma (Intimidation) vs DC 10 + the NPC's Insight + courage and power above/below 5 (5e-style).
        No relationship gate - fear works on strangers - but courage 10 means fearless. Success: they comply this turn.
        Either way they like you less; a failed threat locks threats on them for a few turns (lock_out)."""
        c, p = self.chars[cid], self.player
        src = self.seed["characters"].get(cid, {})
        v = src.get("fixed", {}).get("values", {})
        if v.get("courage", 5) >= 10:
            return {"ok": False, "kind": "intimidation", "why": "you fear nothing, least of all them",
                    "show": [(f"({c['name']} is fearless - threats don't work.)", "dim")]}
        if self.locked_out(cid, "intimidation"):
            return {"ok": False, "kind": "intimidation", "why": "they already tried to scare you and failed",
                    "show": [(f"({c['name']} already called your bluff; try again in {self.locked_out(cid, 'intimidation')} turn(s).)", "dim")]}
        insight = src.get("skills", {}).get("insight", mod(src.get("abilities", {}).get("wis", 10)))
        dc = max(5, 10 + insight + (v.get("courage", 5) - 5) + (v.get("power", 5) - 5) // 2)
        bonus = mod(p["abilities"]["cha"]) + (p["proficiency"] if "intimidation" in p.get("skills", []) else 0)
        nat, txt = d20()
        ok = nat + bonus >= dc
        show = [(f"Intimidation check: {txt}{bonus:+d} = {nat + bonus} vs DC {dc} - {'success' if ok else 'fail'}", "dim")]
        return {"ok": ok, "roll": True, "kind": "intimidation", "dc": dc, "total": nat + bonus, "why": "their threat frightens you" if ok else "their threat doesn't scare you",
                "show": show + [(f"{c['name']} {'is cowed' if ok else 'is not afraid'}.", "react")]}

    def locked_out(self, cid, kind):
        """Turns left before the player may try this social roll (persuasion / intimidation) on this NPC again; 0 = now."""
        until = self.chars[cid].get("locked", {}).get(kind)
        return 0 if until is None else max(0, until - self.state.get("turn", 0) + 1)

    def lock_out(self, cid, out):
        """After a failed social roll the player can't try it on this NPC for 1-5 turns: 1, plus 1 per 4 points it missed by.
        Combat rolls never lock anything."""
        if out and not out["ok"] and out.get("roll") and not out.get("locked"):
            out["locked"] = n = min(5, 1 + (out["dc"] - out["total"] - 1) // 4)
            self.chars[cid].setdefault("locked", {})[out["kind"]] = self.state.get("turn", 0) + n
            self.say(f"(You can't try {out['kind']} on {self.chars[cid]['name']} again for {n} turn(s).)", "dim")

    def persuasion_text(self, cid):
        out = getattr(self, "_persuasion", None)
        if not out:
            return "no request is possible right now."
        if out.get("kind") == "intimidation":
            return (f"The player is THREATENING you. You are frightened ({out['why']}): give in to what they demand - answer their "
                    "questions, and agree if they ask you to come, go somewhere or hand over an item (add the matching tag) - "
                    "but show your fear and resentment." if out["ok"] else
                    f"The player is THREATENING you, and it fails ({out['why']}). Refuse in character - angry, mocking or "
                    "defiant - do NOT add [go], [follow] or [give], and add [refuse] on its own line.")
        if out["ok"]:
            return (f"If the player asks you to come with them, go somewhere, or hand over an item, you AGREE ({out['why']}) "
                    "and add the matching tag.")
        return (f"If the player asks you to come with them, go somewhere, or hand over an item, you REFUSE ({out['why']}). "
                "Say no in character, do NOT add [go], [follow] or [give], and add [refuse] on its own line. "
                "Never promise to do it later.")

    def persuade(self, cid, what):
        """Report the outcome decided before the reply (or decide now if there was none, e.g. scripted callers)."""
        out = getattr(self, "_persuasion", None) or self.persuasion_outcome(cid)
        self._persuasion = None  # one report per reply
        for line in [] if out.get("shown") else out["show"]:
            self.say(*line)
        self.lock_out(cid, out)
        return out["ok"]

    def can_leave(self, cid):
        """Fixed reasons an NPC never leaves: bound spirits, door guards, guarding an item, mid-fight, dead."""
        c, src = self.chars[cid], self.seed["characters"].get(cid, {})
        if not c["alive"] or src.get("bound") or c.get("blocks_exit") or (self.combat and cid in self.combat["order"]):
            return src.get("bound") or f"{c['name']} won't leave."
        if any(e.get("guarded_by") == cid for e in self.locs[c["location"]]["items"]):
            return f"{c['name']} won't leave what they guard."
        return None

    def obeys(self, boss, cid):
        """Will cid do what boss tells them? Fixed rule from the sheets: boss has at least their power, or they are loyal (6+);
        and they must be free to leave. Monsters and the player never take orders."""
        if cid in ("player", boss) or cid not in self.here(True) or self.chars[cid]["kind"] == "monster" or self.can_leave(cid):
            return False
        v = lambda x: self.seed["characters"].get(x, {}).get("fixed", {}).get("values", {})
        return v(boss).get("power", 0) >= v(cid).get("power", 10) or v(cid).get("loyalty", 0) >= 6

    def send(self, cid, to, why, start=None):
        """Start an NPC walking to `to` along connections; advance_npcs() moves them one stop at a time."""
        c = self.chars[cid]
        if to == c["location"]:  # e.g. a long /rest crossed both legs of a schedule: already home
            c.pop("travel", None)
            return True
        route = self.path(c["location"], to) if to in self.locs else None
        if not route or self.can_leave(cid):
            return False
        c["following"] = False
        c["travel"] = {"to": to, "route": route, "why": why, "from": c["location"],
                       "arrive": (self.state["clock"] if start is None else start) + max(1, round(self.miles(c["location"], route[0]) * 20))}
        if c["location"] == self.loc_id():
            self.say(f"{c['name']} sets off toward {self.locs[to]['name']}.", "event")
            if self.talking == cid:
                self.talking = None
        return True

    def advance_npcs(self):
        """Move travellers whose next stop is due, and start fixed schedule trips whose time has come."""
        now, last = self.state["clock"], self.state.get("npc_clock", self.state["clock"])
        self.state["npc_clock"] = now
        for cid, c in self.chars.items():
            if cid == "player" or not c["alive"] or c.get("following"):
                continue
            for e in self.seed["characters"].get(cid, {}).get("schedule", []):
                h, m = map(int, e["at"].split(":"))
                t = (now // 1440) * 1440 + h * 60 + m
                if last < t <= now or last < t - 1440 <= now:
                    self.send(cid, e["to"], e["why"], t if t <= now else t - 1440)
        for cid, c in self.chars.items():
            tr = c.get("travel")
            while tr and c["alive"] and now >= tr["arrive"]:
                frm, nxt = c["location"], tr["route"].pop(0)
                self.move(cid, nxt)
                here = self.loc_id()  # the DM announces every change to the player's scene
                if frm == here and frm != tr.get("from"):  # a start here was announced by send()
                    self.say(f"{c['name']} leaves toward {self.locs[nxt]['name']}.", "event")
                elif nxt == here:
                    self.say(f"{c['name']} arrives from {self.locs[frm]['name']}"
                             + (f", passing through toward {self.locs[tr['to']]['name']}." if tr["route"] else "."), "event")
                if not tr["route"]:
                    c.pop("travel")
                    self.add_memory(cid, "locations", nxt, tr["why"])
                    if tr.get("meet"):
                        self.start_convo(cid, tr["meet"], tr["why"], tr["arrive"])
                    f = tr.get("fetch")
                    if f:
                        t = self.chars.get(f["who"])
                        boss = self.chars[f["for"]]["name"]
                        if t and t["alive"] and t["location"] == nxt and not t.get("travel") and not self.can_leave(f["who"]):
                            self.send(f["who"], f["back_to"], f"{c['name']} came to fetch me: {boss} wanted me.", tr["arrive"])
                            if t.get("travel"):
                                t["travel"]["meet"] = f["for"]
                            self.add_memory(f["who"], "characters", cid, f"{c['name']} fetched me for {boss}.")
                        self.send(cid, f["back_to"], f"I went back to {boss} after fetching {t['name'] if t else f['who']}.", tr["arrive"])
                    break
                tr["arrive"] += max(1, round(self.miles(nxt, tr["route"][0]) * 20))

    def save(self):
        self.sync_world()
        for cid, ch in self.chars.items():
            if not ch.get("summon"):  # summoned creatures live only for one fight
                write_json(self.dir / "characters" / cid / "character.json", ch)
        write_json(self.dir / "world.json", self.world)
        self.rel["player"] = {cid: c["attitude"] for cid, c in self.chars.items() if cid != "player" and not c.get("summon")}
        write_json(self.dir / "relationships.json", self.rel)
        self.state["talking"] = self.talking
        write_json(self.dir / "save.json", self.state)

    def start(self, scenario):
        """Apply the chosen scenario to a freshly built world."""
        p = self.player
        p["location"], p["background"] = scenario["start"], scenario["background"]
        for it in scenario.get("items", []):
            self.add_item(p, it["id"], it.get("qty", 1))
        write_memories(self.dir, "player", scenario.get("player_memories", {}), "seed")
        for cid, mems in scenario.get("npc_memories", {}).items():
            write_memories(self.dir, cid, mems, "seed")
        for cid, att in scenario.get("attitude", {}).items():
            self.chars[cid]["attitude"] = att
        self.state.update({"game": MARK, "started": True, "scenario": scenario, "clock": scenario.get("clock", 480),
                           "completed": False, "dead": False, "log": []})
        self.state["npc_clock"] = self.state["clock"]
        self.sync_world()
        write_json(self.dir / "world_start.json", self.world)  # snapshot of this run's start
        self.save()

    def ripple(self, cid, delta, what):
        """The player changed how `cid` feels (delta). NPCs tied to cid shift too: friends the same way, foes the other way,
        scaled by how strongly they feel about cid (half strength at most). Silent: each remembers what they heard, so
        they can explain the change in conversation when it comes up."""
        for oid, ties in self.rel["npcs"].items():
            r = ties.get(cid)
            o = self.chars.get(oid)
            if not r or not o or oid == cid or not o["alive"]:
                continue
            d = round(delta * r / 200)
            if d:
                o["attitude"] = max(-100, min(100, o["attitude"] + d))
                self.add_memory(oid, "characters", "player",
                                f"I heard {self.player['name']} {what} {self.chars[cid]['name']}, who is {'dear to' if r > 0 else 'no friend of'} me,"
                                f" and I think {'better' if d > 0 else 'worse'} of them for it.")

    def add_memory(self, cid, cat, key, text):
        if cid not in self.chars:
            return
        write_memories(self.dir, cid, {cat: {key: [f"[{self.clock_str()}] {text}"]}}, "play")

    def read_memories(self, cid, cat, key, limit=12):
        folder = self.dir / "characters" / cid / "memory" / cat / key
        files = sorted(folder.glob("*.md")) if folder.exists() else []
        seed = [f for f in files if f.name.startswith("seed")]
        return [f.read_text().strip() for f in seed + [f for f in files if f not in seed][-limit:]]

    # ---------- output ----------
    def say(self, text, style="sys"):
        self.out.append((text, style))

    def npc_say(self, cid, text):
        self.focus = cid
        self.say(f"{self.chars[cid]['name']}: {text}", f"npc:{self.chars[cid]['attitude']}")

    def draw_art(self, prompt, w, h, grid=True):
        """grid=False: picture only (coloured by character type in the UI) - half the output, so big scenes stay fast."""
        system = ART_SYSTEM if grid else ART_SYSTEM_PLAIN
        return parse_art(self.llm.chat(system, [{"role": "user", "content": f"{prompt}\nFill the full size: {w} columns by {h} rows."}],
                                       max_tokens=max(800, w * h), fast=True), w, h)

    def art(self, name, prompt, w, h, fallback, generate=True):
        """LLM ASCII art generated once and cached in <save>/art/ (outside characters/, so new games keep it).
        generate=False (used while drawing the screen) never calls the LLM."""
        p = self.dir / "art" / f"{name}.json"
        if p.exists():
            return read_json(p)
        if not self.llm or not generate:
            return {"art": fallback, "colors": None}
        try:
            a = self.draw_art(prompt, w, h)
        except Exception as e:
            self.say(f"(LLM art error: {e})", "err")
            return {"art": fallback, "colors": None}
        write_json(p, a)
        return a

    def portrait(self, cid, generate=True):
        """Always a picture, never ASCII art: the scenario's pick for this character (the current scenario first, then any
        other - one shared world), portraits.json, their combat class's picture, then a stand-in for their kind."""
        c = self.chars[cid]
        sc = self.state.get("scenario") or {}
        picks = [sc.get("portraits", {}).get(cid)] + [s.get("portraits", {}).get(cid) for s in self.seed["scenarios"].values()]
        picks += [PORTRAITS["characters"].get(cid), PORTRAITS.get("classes", {}).get(c.get("fixed", {}).get("combat_class"))]
        kind = "monster" if c.get("kind") == "monster" else voice.kind_of(c).removeprefix("old_")
        picks += [STAND_INS[kind][sum(map(ord, cid)) % len(STAND_INS[kind])]]
        img = next(p for p in picks if p and (HERE / p).exists())
        return {"image": str(HERE / img)}

    def dm_avatar(self, generate=True):
        img = PORTRAITS.get("dm")
        if img and (HERE / img).exists():
            return {"image": str(HERE / img)}
        return self.art("dm_avatar", "A mysterious hooded dungeon master / storyteller face with glowing eyes, dark-fantasy.", 28, 11,
                        FALLBACK_ART["dm"], generate)

    # ---------- lookups ----------
    def loc_id(self):
        return self.player["location"]

    def loc(self):
        return self.locs[self.loc_id()]

    def here(self, alive=None):
        return [cid for cid, c in self.chars.items() if cid != "player" and c["location"] == self.loc_id()
                and not c.get("travel") and (alive is None or c["alive"] == alive)]

    def clock_str(self):
        t = self.state.get("clock", 0)
        return f"Day {t // 1440 + 1} {t % 1440 // 60:02d}:{t % 60:02d}"

    def item_name(self, iid):
        return self.items.get(iid, {}).get("name", iid)

    def aliases(self, cid):
        n = self.chars[cid]["name"].lower()
        return {cid, cid.replace("_", " "), n, n.split()[0], n.split()[-1], self.token("chars", cid).lower()} - {""}

    def match_char(self, text, ids=None):
        """Longest alias at the start of text -> (cid, rest)."""
        t = text.lower().strip()
        best = (None, text)
        for cid in ids if ids is not None else self.here():
            for a in self.aliases(cid):
                if (t == a or t.startswith(a + " ")) and (best[0] is None or len(a) > best[2]):
                    best = (cid, text[len(a):].strip(), len(a))
        return best[:2]

    def match_item(self, text, entries):
        """entries: list of dicts with 'id'. Exact id/name first, then substring."""
        t = text.lower().strip().removeprefix("the ")
        if not t:
            return None
        for e in entries:
            if t in (e["id"], e["id"].replace("_", " "), self.item_name(e["id"]).lower(), self.token("items", e["id"]).lower()):
                return e
        for e in entries:
            if t in self.item_name(e["id"]).lower() or t in e["id"].replace("_", " "):
                return e
        if " " in t:  # "/use scroll of locate to find Maren": drop trailing words until an item matches
            return self.match_item(t.rsplit(" ", 1)[0], entries)
        return None

    def add_item(self, ch, iid, qty=1):
        for e in ch["inventory"]:
            if e["id"] == iid:
                e["qty"] = round(e["qty"] + qty, 2)
                return
        ch["inventory"].append({"id": iid, "qty": qty})

    def gold(self, ch):
        """Coins are an inventory item ('gold', value 1); fractions are silver and copper."""
        return round(sum(e["qty"] for e in ch["inventory"] if e["id"] == "gold"), 2)

    def move_gold(self, src, dst, n):
        self.remove_item(src, "gold", n)
        self.add_item(dst, "gold", n)

    def remove_item(self, ch, iid, qty=1):
        for e in ch["inventory"]:
            if e["id"] == iid:
                e["qty"] = round(e["qty"] - qty, 2)
                if e["qty"] <= 0:
                    ch["inventory"].remove(e)
                    eq = ch["equipped"]
                    for slot in ("main_hand", "off_hand", "armor"):
                        if eq.get(slot) == iid:
                            eq[slot] = None
                    if iid in eq.get("belt", []):
                        eq["belt"].remove(iid)
                return True
        return False

    def locked(self, action, item, target=None):
        """Scenario locks: fixed, not LLM-driven. Returns refusal text or None."""
        sc = self.state.get("scenario", {}).get("id")
        for lk in self.seed["locks"]:
            if lk["action"] == action and lk["item"] == item and lk.get("target") in (None, target) and lk["scenario"] != sc:
                return lk["msg"]
        return None

    def ac(self, ch):
        if ch["kind"] != "player":
            return ch["ac"]
        eq, dexm = ch["equipped"], mod(ch["abilities"]["dex"])
        arm = self.items.get(eq.get("armor") or "")
        un = self.seed["classes"].get(ch.get("class_id"), {}).get("unarmored")  # barbarian CON / monk WIS
        base = arm["ac"] + min(dexm, arm.get("dex_cap", 99)) if arm else 10 + dexm + (mod(ch["abilities"][un]) if un else 0)
        off = self.items.get(eq.get("off_hand") or "", {})
        return self.ac_mods(ch, base + (2 if off.get("type") == "shield" else 0), unarmored=not arm)

    def status(self):
        p, eq = self.player, self.player["equipped"]

        def slot(iid):
            if not iid:
                return ""
            it, qty = self.items.get(iid, {}), next((e["qty"] for e in p["inventory"] if e["id"] == iid), 0)
            return f"{it.get('name', iid)}" + (f" x{qty}" if qty > 1 else "") + (f"\n{it['damage']}" if it.get("damage") else
                                                                                 f"\nheals {it['heal']}" if it.get("heal") else "")
        belt = [slot(i) for i in eq["belt"]] + [""] * (BELT_SLOTS - len(eq["belt"]))
        sc = self.state.get("scenario", {})
        return {"name": p["name"], "race": p["race"], "class": p["class"], "level": p["level"], "hp": p["hp"],
                "max_hp": p["max_hp"], "slots": self.slot_text() if any(self.max_slots()) else "", "xp": p.get("xp", 0),
                "temp_hp": p.get("temp_hp", 0), "ac": self.ac(p),
                "clock": self.clock_str(), "location": self.loc()["name"],
                "main": self.item_name(eq["main_hand"]) if eq["main_hand"] else "-",
                "off": self.item_name(eq["off_hand"]) if eq["off_hand"] else "-",
                "armor": self.item_name(eq["armor"]) if eq["armor"] else "-", "belt": belt,
                "right": slot(eq["main_hand"]), "left": slot(eq["off_hand"]), "speed": p["speed"],
                "move": self.combat["move"] if self.combat else p["speed"], "focus": self.focus,
                "inventory": [(self.item_name(e["id"]), e["qty"], self.token("items", e["id"])) for e in p["inventory"]],
                "prompts": self.state.get("prompts", []),
                "talking": self.chars[self.talking]["name"] if self.talking else None,
                "combat": self.combat_line(), "mission": sc.get("title", ""), "completed": self.state.get("completed"),
                "effects": self.active_effects(), "period": self.day_period(), "positions": list(self.positions()),
                "teams": ([p["name"]] + [self.chars[c]["name"] for c in self.combat.get("allies", []) if self.chars[c]["alive"]],
                          [self.chars[c]["name"] for c in self.foes()]) if self.combat else
                         ([p["name"]] + [c["name"] for c in self.chars.values() if c.get("following") and c["alive"]], [])}  # your party

    def active_effects(self):
        """What is on the player right now, for the effects panel: spells and conditions, concentration, and the
        magic of items they've felt (curses show only once they've bitten)."""
        p, out = self.player, []
        for e in p.get("effects", []):
            out.append(e["name"] + (f" ({e['condition']})" if e.get("condition") else "")
                       + (f" - {e['rounds']} rds" if e.get("rounds", 0) > 1 else ""))
        if p.get("conc"):
            out.append(f"Concentrating: {self.spells[p['conc']['spell']]['name']}")
        felt = set(p.get("felt_effects", []))
        for m in self.item_mods(p):
            if f"{m['item']}:{m['id']}" in felt:
                out.append(f"{m['name']} ({self.item_name(m['item'])})" + (" CURSE" if m["kind"] == "curse" else ""))
        return out

    def day_period(self):
        h = self.state.get("clock", 0) % 1440 // 60
        return next(n for end, n in ((5, "Night"), (7, "Dawn"), (12, "Morning"), (14, "Midday"), (18, "Afternoon"),
                                     (21, "Evening"), (24, "Night")) if h < end)

    # ---------- command dispatch ----------
    def handle(self, line):
        self.out, self.overlay = [], None
        line = line.strip()
        if not line:
            return []
        self.state["turn"] = self.state.get("turn", 0) + 1  # one per command: social-roll lockouts count these
        if self.state.get("dead"):
            self.say("You are dead. Start a new game.", "err")
            return self.out
        self.state["prompts"] = (self.state.get("prompts", []) + [line])[-60:]
        for f in self.fixes:
            self.say(f"[world check] {f}", "err")
        self.state.setdefault("npc_clock", self.state.get("clock", 0))
        self.fixes = []
        self.refresh_items()
        is_cmd = line.startswith("/")
        word, _, arg = line.lstrip("/").partition(" ")
        if self.state.get("offer"):
            answer = {"yes": "yes", "y": "yes", "deal": "yes", "agree": "yes", "no": "no", "n": "no"}.get(line.lstrip("/").strip(" .!").lower())
            if answer:
                (self.cmd_yes if answer == "yes" else self.cmd_no)()
                return self.out
            self.state.pop("offer")  # anything else walks away from it
        fn = getattr(self, f"cmd_{ALIASES.get(word.lower(), word.lower())}", None)
        if fn and (is_cmd or not self.talking):
            if self.combat and fn.__name__.removeprefix("cmd_") not in COMBAT_OK:
                self.say("You're in combat! Try /attack, /cast, /use, /approach, /retreat, /dash, /dodge, /go <exit> or /end.", "err")
            elif self.combat and self.combat.get("berserk") and fn.__name__.removeprefix("cmd_") not in BERSERK_OK:
                self.say("You are berserk! You can only /attack, /approach or /end until no foe stands.", "err")
            else:
                fn(arg.strip())
        elif is_cmd:
            self.say(f"Unknown command '/{word}'. Type /help.", "err")
        elif self.combat:
            self.say("You're in combat - use /commands (see /help).", "err")
        elif self.talking:
            self.speak(self.talking, line)
        else:
            self.cmd_do(line)
        self.advance_npcs()
        self.update_convos()
        self.update_quests()
        if not self.combat:
            self.check_aggro()
        if not self.combat and any(ch.get("summon") for ch in self.chars.values()):
            self.clear_summons()
        self.tick_clock()
        self.refresh_items()
        if not self.combat and not self.talking:
            self.focus = None  # /bye, walking off, a fight ending: the portrait goes back to showing the place
        if self.combat and self.focus not in self.foes() and self.foes():
            self.focus = self.foes()[0]  # target fell (or none picked yet): show the next opponent
        if self.focus in self.chars:  # make sure the portrait pane has art (inside handle = on the UI's worker thread)
            self.portrait(self.focus)
        self.state["log"] = (self.state.get("log", []) + [list(m) for m in self.out])[-300:]
        self.save()
        return self.out

    # ---------- exploration ----------
    def cmd_help(self, arg=""):
        self.overlay = {"kind": "window", "title": "Commands",
                        "lines": [(f"{c:<30} {d}", "sys") for c, d in HELP]
                        + [("", "sys"), ("Plain text talks to whoever you're talking to; otherwise it is treated as /do.", "dim")]}

    def cmd_look(self, arg=""):
        loc = self.loc()
        self.say(f"== {loc['name']} ==  ({self.clock_str()})", "good")
        self.say(loc["description"], "place")
        for cid in self.here():
            c = self.chars[cid]
            if c["alive"]:
                self.say(f"  {c['name']} ({c['class']}) - {attitude_label(c['attitude'])}" + ("  [local - ask around]" if c.get("generic") else ""),
                         f"tag:{c['attitude']}")
            else:
                self.say(f"  The corpse of {c['name']}" + (" (has items)" if c["inventory"] else ""), "dim")
        for cv in self.convos_here():
            self.say(f"  {self.chars[cv['a']]['name']} and {self.chars[cv['b']]['name']} are talking to each other. (/listen)", "dim")
        if loc["items"]:
            self.say("On the ground: " + ", ".join(f"{self.item_name(e['id'])}" + (f" x{e['qty']}" if e["qty"] > 1 else "")
                                                   for e in loc["items"]), "sys")
        self.say("Exits: " + ", ".join(f"{k} {self.token('locs', v['to'])}" + (f" ({v['miles']} mi)" if v["miles"] >= 0.5 else "")
                                       + (" (sealed)" if v.get("locked") else "") for k, v in self.exits().items()), "sys")

    # ---------- NPC-to-NPC conversations ----------
    def can_chat(self, cid, open_=False):
        """open_ = a talk the player is part of (one NPC turned to another in front of them)."""
        c = self.chars.get(cid)
        return bool(c) and cid != "player" and c["alive"] and c["kind"] != "monster" and c.get("talkable", True) \
            and not c.get("travel") and (open_ or cid != self.talking) and not (self.combat and cid in self.combat["order"])

    def start_convo(self, a, b, topic, now=None, open_=False, said=()):
        """Track who is talking to whom: state["convos"] = [{a, b, loc, topic, until, said, open}]."""
        cv = self.state.setdefault("convos", [])
        if open_:  # an open talk replaces whatever these two were doing
            cv[:] = [x for x in cv if not {a, b} & {x["a"], x["b"]}]
        if a == b or not (self.can_chat(a, open_) and self.can_chat(b, open_)) \
                or self.chars[a]["location"] != self.chars[b]["location"] or any({a, b} & {x["a"], x["b"]} for x in cv):
            return False
        cv.append({"a": a, "b": b, "loc": self.chars[a]["location"], "topic": topic, "open": open_,
                   "until": (self.state["clock"] if now is None else now) + random.randint(20, 45), "said": list(said)})
        return True

    def update_convos(self):
        """End talks that can't go on; sometimes start new ones between NPCs who share a place."""
        now = self.state["clock"]
        last = self.state.get("convo_clock", now)
        self.state["convo_clock"] = now
        self.state["convos"] = [x for x in self.state.get("convos", []) if now < x["until"] and all(
            self.can_chat(i, x.get("open")) and self.chars[i]["location"] == x["loc"] for i in (x["a"], x["b"]))]
        if now <= last:
            return
        busy = {i for x in self.state["convos"] for i in (x["a"], x["b"])}
        by_loc = {}
        for cid in self.chars:
            if cid not in busy and self.can_chat(cid):
                by_loc.setdefault(self.chars[cid]["location"], []).append(cid)
        for people in by_loc.values():  # about one new talk per pair-place per hour
            if len(people) >= 2 and random.random() < min(1.0, (now - last) / 60):
                self.start_convo(*random.sample(people, 2), "whatever is on their minds", now)

    def convos_here(self):
        return [x for x in self.state.get("convos", []) if x["loc"] == self.loc_id()]

    def cmd_listen(self, arg=""):
        cvs = self.convos_here()
        if arg:
            who, _ = self.match_char(arg, self.here())
            cvs = [x for x in cvs if who in (x["a"], x["b"])]
        if not cvs:
            busy = arg and who and who == self.talking
            self.say(f"{self.chars[who]['name']} is talking to you, not to someone else." if busy else
                     "Nobody here is talking to each other right now." if not arg else "They aren't talking with anyone.", "err")
            return
        cv = cvs[0]
        a, b = self.chars[cv["a"]], self.chars[cv["b"]]
        self.state["clock"] += 10
        self.say(f"You listen in on {a['name']} and {b['name']}...", "dim")
        if not self.llm:
            self.say("They keep their voices too low to make out.", "narr")
            return
        prof = lambda c: json.dumps({k: c.get(k) for k in ("name", "short", "race", "class", "description", "fixed")})
        mem = lambda x, y: "; ".join(self.read_memories(x, "characters", y, 6)) or "nothing in particular"
        system = f"""Write what two characters in a dark-fantasy tabletop RPG say to each other, overheard by the player.
WORLD: {self.world['world']['summary']}
PLACE: {self.loc()['name']}. TIME: {self.clock_str()}. TOPIC: {cv['topic']}
{a['name']}'s FIXED PROFILE (canon): {prof(a)}
{b['name']}'s FIXED PROFILE (canon): {prof(b)}
{a['name']} remembers about {b['name']}: {mem(cv['a'], cv['b'])}
{b['name']} remembers about {a['name']}: {mem(cv['b'], cv['a'])}
What each knows about the player {self.player['name']}: {a['name']}: {mem(cv['a'], 'player')} | {b['name']}: {mem(cv['b'], 'player')}
ALREADY SAID: {' / '.join(cv['said']) or '(they just started)'}
SPEAKERS: {self.token('chars', cv['a'])} {a['name']}, {self.token('chars', cv['b'])} {b['name']}
{self.code_lists()}
RULES: Continue the conversation with 3-6 short alternating lines (speaker = their code), brief actions in *asterisks*.
{'The player is standing right there and they know it.' if cv.get('open') else "They don't know the player is listening."} Stay true to temperament and values; reveal secrets only if they'd plausibly say them to each other.
Nobody moves, fights or hands anything over."""
        try:
            r = self.llm.structured(system, [{"role": "user", "content": "Continue."}], "overheard", max_tokens=700)
        except Exception as e:
            self.say(f"(LLM error: {e})", "err")
            return
        summary, lines = self.clean_tokens(r.get("summary", "")).strip(), []
        for ln in r.get("lines", []):
            sid = self.ref_id("chars", ln.get("speaker", ""))
            spk = self.chars[sid] if sid in (cv["a"], cv["b"]) else None
            words = self.clean_tokens(ln.get("words", "")).strip()
            if spk and words:
                lines.append(f"{spk['name']}: {words}")
                self.say(lines[-1], f"npc:{spk['attitude']}")
        self.note_refs(None, [x for ln in lines for x in self.refs_in(ln)])
        cv["said"] = (cv["said"] + lines)[-8:]
        note = summary or (lines[-1] if lines else "")
        self.add_memory(cv["a"], "characters", cv["b"], f"Talked with {b['name']}: {note}")
        self.add_memory(cv["b"], "characters", cv["a"], f"Talked with {a['name']}: {note}")
        self.add_memory("player", "characters", cv["a"], f"Overheard {a['name']} and {b['name']}: {note}")

    def cmd_map(self, arg=""):
        """/map [page number or name]: the page with your location, or the one asked for. Left/Right flip pages."""
        pages = PORTRAITS.get("maps", [])
        if not pages:
            return self.say("This world has no map.", "err")
        a = arg.strip().lower()
        i = (int(a) - 1 if a.isdigit() else next((n for n, m in enumerate(pages) if a and a in m["name"].lower()), None)) if a else None
        self.overlay = self.map_overlay(map_page(self.loc()["name"])[0] if i is None else max(0, min(i, len(pages) - 1)))

    def map_overlay(self, i, highlight=None):
        """Map page i as a full-screen overlay (highlight = a label name to mark). A page without a picture yet shows its
        labels on a blank page."""
        pages = PORTRAITS["maps"]
        i %= len(pages)
        m = pages[i]
        img = m.get("image") and HERE / m["image"]
        hid = self.unfound_places()
        labels = [l for l in m["labels"] if l[0] not in hid]
        art = {"image": str(img), "labels": labels} if img and img.exists() else {"labels": labels}
        return {"kind": "full", "title": f"Map: {m['name']}" + (f" (page {i + 1}/{len(pages)})" if len(pages) > 1 else ""),
                "caption": "", "art": art, "page": i, "pages": len(pages), "highlight": highlight}

    def map_find(self, query):
        """Map-screen search by place name or shorthand code (or a page's name).
        -> {"overlay": ...} (the page, place highlighted), {"ask": [(option, overlay), ...]} when the place is the way into
        a page of its own (open that page, or find the place itself), or {"error": text}."""
        q = query.strip().strip("[]").lower()
        if not q:
            return {"error": "Type a place name or its code."}
        pages = PORTRAITS.get("maps", [])
        page = next((n for n, m in enumerate(pages) if q in (m["name"].lower(), m["name"].lower().removeprefix("the "))), None)
        if page is not None:
            return {"overlay": self.map_overlay(page)}
        name = lambda lid: self.locs[lid]["name"]
        hid = self.unfound_places()
        hits = [l for l in ([l for l in self.locs if self.short("locs", l).lower() == q] or [l for l in self.locs if name(l).lower() in (q, "the " + q)]
                or [l for l in self.locs if q in name(l).lower()]) if name(l).removeprefix("The ") not in hid]
        if not hits:
            return {"error": f"No place called '{query.strip()}' on the map."}
        lid = hits[0]
        here, lab = map_page(name(lid))
        found = self.map_overlay(here, lab and lab[0])
        inner = sorted({map_page(name(e["to"]))[0] for e in self.locs[lid]["exits"].values()} - {here})
        if inner:  # a doorway to another page (e.g. the island over the Iron Cube): which one did they mean?
            return {"ask": [(f"Open the {pages[p]['name'].removeprefix('The ')} page", self.map_overlay(p)) for p in inner]
                    + [(f"Find {name(lid)} on the {pages[here]['name'].removeprefix('The ')} map", found)]}
        return {"overlay": found}

    def cmd_scene(self, arg=""):
        if not self.llm:
            self.say("/scene needs an LLM connection.", "err")
            return
        loc = self.loc()
        who = ", ".join(f"{self.chars[c]['name']} ({self.chars[c]['description']})" for c in self.here(True)) or "nobody"
        try:
            art = self.draw_art(f"A wide landscape scene. Place: {loc['name']}. {loc['description']}\n"
                                f"Characters present: {who}\nTime of day: {self.clock_str()}", 80, 24, grid=False)
        except Exception as e:
            self.say(f"(LLM error: {e})", "err")
            return
        self.overlay = {"kind": "full", "title": loc["name"], "art": art, "caption": ""}

    def unfound_places(self):
        """Map label names of places you can't reach from here without going through a secret door nobody has found yet."""
        seen, todo = {self.loc_id()}, [self.loc_id()]
        while todo:
            for e in self.locs[todo.pop()]["exits"].values():
                if e["to"] not in seen and not (e.get("secret") and e.get("locked")):
                    seen.add(e["to"])
                    todo.append(e["to"])
        return {v["name"].removeprefix("The ") for l, v in self.locs.items() if l not in seen}

    def exits(self):
        """This place's exits, minus secret doors nobody has found yet."""
        return {k: v for k, v in self.loc()["exits"].items() if not (v.get("secret") and v.get("locked"))}

    def exit_key(self, arg):
        exits = self.exits()
        key = next((k for k in exits if k == arg.lower()), None) or next((k for k in exits if k.startswith(arg.lower()) and arg), None) \
            or next((k for k, v in exits.items() if arg and self.token("locs", v["to"]).lower() == arg.lower()), None)
        if not key:
            self.say(f"No exit '{arg}'. Exits: {', '.join(k + ' ' + self.token('locs', v['to']) for k, v in exits.items())}", "err")
        return key

    def blockers(self):
        """Guards here who have said you're not leaving (their [block]); it lapses once you or they are elsewhere."""
        here = self.loc_id()
        return [c for c in self.here(True) if self.chars[c].get("blocking") == here and self.chars[c]["alive"]]

    def cmd_flee(self, arg):
        """Get away from guards blocking you, the way you flee a fight: a fight starts and they get opportunity attacks."""
        key = self.exit_key(arg)
        if not key:
            return
        if self.loc()["exits"][key].get("locked"):
            self.say(self.loc()["exits"][key]["locked"], "narr")
            return
        bl = [] if self.combat else self.blockers()
        if bl:
            for cid in bl:
                self.chars[cid].pop("blocking", None)
            self.say(f"You try to slip past {', '.join(self.chars[c]['name'] for c in bl)}!", "combat")
            self.start_combat(bl, dist=5, by="player")  # they stand in your path
            if not self.combat or self.state.get("dead"):
                return
            if self.combat["turn"] != "player" or self.player["hp"] <= 0:
                self.say("They're on you before you can break away. /flee again on your turn.", "combat")
                return
        self.cmd_go(key)

    def cmd_go(self, arg):
        exits = self.loc()["exits"]
        key = self.exit_key(arg)
        if not key:
            return
        if exits[key].get("locked"):  # a sealed door: opened only by a location "uses" entry that unlocks it
            self.say(exits[key]["locked"], "narr")
            return
        rite = next((u for u in self.loc().get("uses", {}).values() if u.get("done") and u.get("wakes_on_leave")), None)
        woke = [c for c in (rite or {}).get("wakes_on_leave", []) if self.chars[c]["alive"] and not self.chars[c]["aggressive"]]
        if woke and not self.combat and not self.state.get("completed"):
            for c in woke:
                self.chars[c].update(aggressive=True, attitude=-100)
            self.say(rite.get("wake_text", "Something stirs behind you."), "combat")
            self.check_aggro()
            return
        bl = [] if self.combat else self.blockers()
        if bl:
            self.say(f"{' and '.join(self.chars[c]['name'] for c in bl)} {'blocks' if len(bl) == 1 else 'block'} your way - "
                     f"you can't just walk off. Talk your way out, or /flee {key} (they get an attack as you go).", "combat")
            return
        for cid in self.here(True):
            c = self.chars[cid]
            if c.get("blocks_exit") == key and not self.combat:
                self.say(f"{c['name']} moves to block the way!", "combat")
                self.start_combat([cid])
                return
        if self.combat:
            if self.combat["turn"] != "player":
                self.say("It's not your turn.", "err")
                return
            if not self.combat["disengaged"]:
                for cid in self.foes():
                    if self.combat["dist"][cid] <= 5:
                        self.say(f"{self.chars[cid]['name']} gets an opportunity attack as you flee!", "combat")
                        self.npc_attack(cid, self.chars[cid]["attacks"][0])
                if self.state.get("dead"):
                    return
                if self.player["hp"] <= 0:
                    self.end_player_turn()
                    return
            self.say("You flee the fight!", "combat")
            self.end_combat("fled")
        self.talking = None
        miles = exits[key]["miles"]
        self.state["clock"] += round(miles * 20)  # 5e normal pace: 3 miles per hour
        self.move("player", exits[key]["to"])
        if miles >= 0.5:
            self.say(f"You travel {miles} miles ({round(miles * 20)} min).", "dim")
        self.cmd_look()
        t = self.loc().get("trap")
        if t and t.get("when") in (None, self.state.get("ending_id")):  # "when": armed only after that ending
            self.spring_trap(t)

    def passive_perception(self):
        p = self.player
        return 10 + mod(p["abilities"]["wis"]) + (p["proficiency"] if "perception" in p["skills"] else 0)

    def spring_trap(self, t):
        """A location trap (loc["trap"], or a "uses" entry's "trap"): spotted by passive Perception (or an earlier
        successful /search here when avoid_if_searched), otherwise a saving throw against its damage."""
        if t.get("spotted") or (t.get("sprung") and t.get("once", True)):
            return
        if (t.get("spot") and self.passive_perception() >= t["spot"]) or \
                (t.get("avoid_if_searched") and (self.loc().get("hidden") or {}).get("found")):
            t["spotted"] = True
            self.say(t.get("spotted_text", "You spot a trap and step around it."), "good")
            return
        t["sprung"] = True
        p, abil = self.player, t.get("save", "dex")
        flat, adv = self.save_bonus(p, abil)
        nat, txt = d20(adv)
        sv = nat + mod(p["abilities"][abil]) + flat
        dmg, dtxt = roll(t["damage"])
        ok = sv >= t["dc"]
        if ok:
            dmg = dmg // 2 if t.get("half", True) else 0
        if not self.combat:  # shortcut: out of combat a trap leaves you at 1 HP (no death-save loop outside fights)
            dmg = min(dmg, p["hp"] - 1)
        self.say(f"{t['text']} {abil.upper()} save {txt}={sv} vs DC {t['dc']} - {'saved' if ok else 'failed'}: {max(dmg, 0)} damage ({dtxt}).",
                 "combat" if ok else "err")
        if dmg > 0:
            self.damage_player(dmg, weapon=False, dtype=t.get("type"))

    def use_here(self, iid, spec):
        """A location "uses" entry: what using this item here does (a check, a trap on the way, harm to a kind of
        creature here, sealed exits opened). Done once unless "once": false."""
        if spec.get("done"):
            self.say(spec.get("done_text", "You have already done that here."), "narr")
            return
        if spec.get("trap"):
            self.spring_trap(spec["trap"])
            if self.player["hp"] <= 0:
                return
        ck = spec.get("check")
        if ck:
            p = self.player
            nat, txt = d20()
            total = nat + mod(p["abilities"][ck["abil"]])
            self.say(f"{ck['abil'].upper()} check {txt}{mod(p['abilities'][ck['abil']]):+d}={total} vs DC {ck['dc']}", "dim")
            if total < ck["dc"]:
                self.say(ck["fail"], "narr")
                return
        self.say(spec["text"], "good")
        harm = spec.get("harms")
        if harm:
            for cid in self.here(True):
                if self.chars[cid].get("race") == harm["race"]:
                    dmg, dtxt = roll(harm["damage"])
                    self.say(f"{self.chars[cid]['name']} takes {dmg} {harm.get('type', '')} damage ({dtxt}).", "good")
                    self.hurt(cid, dmg)
        for cid in spec.get("frees", []):  # restless spirits laid to rest
            if self.chars[cid]["alive"]:
                self.chars[cid]["alive"] = False
                self.say(f"{self.chars[cid]['name']} is at peace at last, and fades away.", "good")
        self.open_ways(spec.get("unlock", []))
        if spec.get("once", True):
            spec["done"] = True

    def open_ways(self, pairs):
        """Unseal exits: [[location id, exit name], ...]."""
        for lid, ex in pairs:
            if self.locs[lid]["exits"][ex].pop("locked", None):
                self.add_memory("player", "locations", lid, f"I opened the way '{ex}' here.")
        if pairs:
            self.sync_world()  # connections now include the opened doors

    def check_aggro(self):
        foes = [c for c in self.here(True) if self.chars[c]["aggressive"] and self.chars[c]["attitude"] <= -50]
        if foes and self.player["hp"] > 0:
            self.say("Hostiles attack!", "combat")
            self.start_combat(foes)

    def cmd_who(self, arg=""):
        for cid in self.here(True):
            c = self.chars[cid]
            self.say(f"{c['name']}: {c['description']}  [{attitude_label(c['attitude'])} {c['attitude']:+d}]", f"tag:{c['attitude']}")
        if not self.here(True):
            self.say("Nobody else is here.", "sys")

    def cmd_inventory(self, arg=""):
        p = self.player
        self.say("Inventory: " + ", ".join(
            f"{self.token('items', e['id'])} {self.item_name(e['id'])}" + (f" x{e['qty']}" if e["qty"] > 1 else "") for e in p["inventory"])
            + "   - /explain {code} for details, /equip <item> [main|off|belt]", "good")

    def cmd_equip(self, arg):
        if self.combat and not self.my_turn():
            return
        p, eq = self.player, self.player["equipped"]
        words = arg.split()
        slot = words.pop() if words and words[-1] in ("main", "off", "belt") else None
        e = self.match_item(" ".join(words), p["inventory"])
        if not e:
            self.say("You don't have that.", "err")
            return
        iid, it = e["id"], self.items.get(e["id"], {})
        t = it.get("type")
        slot = slot or {"weapon": "main", "shield": "off", "armor": "armor"}.get(t, "belt")
        replaced = {"main": [eq["main_hand"]] + ([eq["off_hand"]] if "two-handed" in it.get("props", []) else []),
                    "off": [eq["off_hand"]], "armor": [eq["armor"]]}.get(slot, [])
        worn = iid in (eq["main_hand"], eq["off_hand"], eq["armor"])
        stuck = next((h for h in replaced if h and h != iid and self.bound(h)), None) or (iid if worn and slot == "belt" and self.bound(iid) else None)
        if stuck:
            self.say(self.bound(stuck), "err")
            return
        self.cmd_unequip(iid, quiet=True)
        if slot == "armor":
            if t != "armor":
                self.say("That isn't armor.", "err")
                return
            eq["armor"] = iid
        elif slot == "belt":
            if len(eq["belt"]) >= BELT_SLOTS:
                self.say(f"Your belt is full ({BELT_SLOTS} slots).", "err")
                return
            eq["belt"].append(iid)
        elif slot == "main":
            eq["main_hand"] = iid
            if "two-handed" in it.get("props", []):
                eq["off_hand"] = None
        else:
            main = self.items.get(eq["main_hand"] or "", {})
            if "two-handed" in main.get("props", []):
                self.say(f"Your {main['name']} needs both hands.", "err")
                return
            eq["off_hand"] = iid
        self.say(f"{it.get('name', iid)} -> {slot}.", "good")
        self.gear_turn()

    def gear_turn(self):
        """In a fight, changing what you hold or wear takes your whole turn."""
        if self.combat:
            self.say("(Changing your gear took your turn.)", "dim")
            self.end_player_turn()

    def cmd_unequip(self, arg, quiet=False):
        if self.combat and not quiet and not self.my_turn():
            return
        eq = self.player["equipped"]
        e = self.match_item(arg, self.player["inventory"]) if not quiet else {"id": arg}
        if not e:
            self.say("You don't have that.", "err")
            return
        if not quiet and self.bound(e["id"]):
            self.say(self.bound(e["id"]), "err")
            return
        for s in ("main_hand", "off_hand", "armor"):
            if eq[s] == e["id"]:
                eq[s] = None
        if e["id"] in eq["belt"]:
            eq["belt"].remove(e["id"])
        if not quiet:
            self.say(f"{self.item_name(e['id'])} goes back in your pack.", "sys")
            self.gear_turn()

    def cmd_take(self, arg):
        loc = self.loc()
        e = self.match_item(arg, loc["items"])
        if not e:
            self.say("You don't see that here. (Use /loot <corpse> for bodies.)", "err")
            return
        msg = self.locked("take", e["id"]) or self.items.get(e["id"], {}).get("fixed")  # fixed: set into the place (/use it there)
        if msg:
            self.say(msg, "narr")
            return
        g = e.get("guarded_by")
        if g and self.chars[g]["alive"] and self.chars[g]["location"] == self.loc_id():
            self.say(f"{self.chars[g]['name']} lunges to stop you!", "combat")
            self.start_combat([g])
            return
        loc["items"].remove(e)
        self.add_item(self.player, e["id"], e["qty"])
        self.say(f"You take the {self.item_name(e['id'])}.", "good")
        for w in self.here(True):
            self.add_memory(w, "locations", self.loc_id(), f"I saw {self.player['name']} take the {self.item_name(e['id'])}.")

    def cmd_drop(self, arg):
        e = self.match_item(arg, self.player["inventory"])
        if not e:
            self.say("You don't have that.", "err")
            return
        if self.bound(e["id"]):
            self.say(self.bound(e["id"]), "err")
            return
        qty = e["qty"]
        self.remove_item(self.player, e["id"], qty)
        self.loc()["items"].append({"id": e["id"], "qty": qty})
        self.say(f"You drop the {self.item_name(e['id'])}.", "sys")

    def cmd_loot(self, arg):
        cid, _ = self.match_char(arg, self.here(False))
        if not cid:
            self.say("No such corpse here.", "err")
            return
        c = self.chars[cid]
        got = [f"{self.item_name(e['id'])} x{e['qty']}" for e in c["inventory"]]
        for e in list(c["inventory"]):
            self.add_item(self.player, e["id"], e["qty"])
        c["inventory"] = []
        self.say(f"You loot {c['name']}: " + (", ".join(got) or "nothing."), "good")

    def npc_gives(self, cid, gtag, asked, convinced):
        """[give:item xN]: an NPC hands the player anything they choose.
        - from their inventory, or any ordinary (non-quest) item - one the item list lacks is created ("a crust of bread")
        - quest objects only if they actually hold one
        - shop wares the player paid for are counted against the price list
        - a persuasion roll only when the player asked for it; a gift the NPC offers freely just happens"""
        c, gtag = self.chars[cid], gtag.strip()
        n = max(1, int((re.search(r"\bx?\s*(\d+)\b", gtag) or [0, 1])[1]))
        name = re.sub(r"\s*\bx?\s*\d+\b\s*", " ", gtag).strip(" :-")
        gid = self.ref_id("items", name)
        held = next((e["qty"] for e in c["inventory"] if e["id"] == gid), 0) if gid else 0
        if not held:  # interaction rule: only what is in their own pack
            self.say(f"({c['name']} has no {self.item_name(gid) if gid else name} to give.)", "dim")
            return
        price, credit = self.shop(cid).get(gid), c.get("credit", 0)
        n = min(n, held)
        if price and credit:  # paid wares cost what the sheet says
            if credit < price * n:
                n = credit // price
                if not n:
                    self.say(f"({self.item_name(gid)} costs {price} gold; you've paid {credit}. /buy or /give gold first.)", "dim")
        if not n or self.locked("take", gid):
            return
        if not credit and asked and not convinced(f"hand over the {self.item_name(gid)}"):
            return
        if price or gid == "gold":  # paid wares and change both count against what the player paid
            c["credit"] = max(0, credit - (price or 1) * n)
        self.remove_item(c, gid, n)
        self.add_item(self.player, gid, n)
        self.say(f"{c['name']} gives you: {self.item_name(gid)}" + (f" x{n}" if n > 1 else "") + ".", "good")
        self.add_memory(cid, "characters", "player", f"I gave {self.player['name']} {n} {self.item_name(gid)}.")
        self.add_memory("player", "characters", cid, f"{c['name']} gave me {n} {self.item_name(gid)}.")

    def shop(self, cid):
        """A shopkeeper's price list from the seed: {item_id: gold}. Stock is their inventory."""
        return self.seed["characters"].get(cid, {}).get("shop", {})

    def wares(self, cid):
        inv = {e["id"]: e["qty"] for e in self.chars[cid]["inventory"]}
        return [(iid, price, inv.get(iid, 0)) for iid, price in self.shop(cid).items()]

    def shop_text(self, cid):
        if not self.shop(cid):
            return ""
        w = ", ".join(f"{self.token('items', iid)} {self.item_name(iid)} {price} gold, {n} left" for iid, price, n in self.wares(cid))
        return (f"YOU ARE A SHOPKEEPER. You sell ONLY these, at ONLY these prices (stock is limited): {w}. "
                "Quote these prices; once the player has paid, hand over what the payment covers with give.")

    def cmd_shop(self, arg=""):
        sellers = [c for c in self.here() if self.shop(c)]
        if arg:
            cid, _ = self.match_char(arg, self.here())
            sellers = [cid] if cid in sellers else []
        if not sellers:
            self.say("Nobody here is selling anything." if not arg else "They don't sell anything.", "err")
            return
        for cid in sellers:
            self.say(f"{self.chars[cid]['name']} sells:  (/buy <item> [xN])", "good")
            for iid, price, n in self.wares(cid):
                self.say(f"  {self.item_name(iid):<24} {price:>4} gold   " + (f"{n} left" if n else "sold out"), "sys" if n else "dim")

    def cmd_buy(self, arg):
        m = re.fullmatch(r"\s*(?:(\d+)\s*x?\s+)?(.+?)(?:\s+x\s*(\d+))?(?:\s+from\s+(.+))?\s*", arg or "")
        if not m:
            self.say("Usage: /buy <item> [xN] [from <name>]", "err")
            return
        qty = int(m.group(1) or m.group(3) or 1)
        sellers = [c for c in self.here() if self.shop(c)]
        if m.group(4):
            who, _ = self.match_char(m.group(4), self.here())
            sellers = [who] if who in sellers else []
        stock = [(c, e) for c in sellers for e in [self.match_item(m.group(2), [x for x in self.chars[c]["inventory"] if x["id"] in self.shop(c)])] if e]
        if not stock:
            self.say("Nobody here sells that. (/shop to see what's for sale)", "err")
            return
        cid, e = stock[0]
        c, p, price = self.chars[cid], self.player, self.shop(cid)[e["id"]]
        qty = min(qty, e["qty"])
        if self.gold(p) < price * qty:
            self.say(f"{self.item_name(e['id'])} costs {price} gold" + (f" each ({price * qty} for {qty})" if qty > 1 else "")
                     + f"; you have {self.gold(p)}.", "err")
            return
        self.offer("buy", cid, e["id"], qty, price * qty)

    def offer(self, kind, cid, iid, qty, total):
        """Trades are agreed first: quote the price, then /yes or /no."""
        self.state["offer"] = {"kind": kind, "cid": cid, "iid": iid, "qty": qty, "price": total}
        what = self.item_name(iid) + (f" x{qty}" if qty > 1 else "")
        self.npc_say(cid, self.cite(f"That'll be {total} gold for the {what}. Do we have a deal?" if kind == "buy" else
                                    f"I'll give you {total} gold for your {what}. Do we have a deal?"))
        self.say("(/yes to agree, /no to refuse)", "dim")

    def sell_price(self, cid, iid):
        """What an NPC pays per item: 60% of its value at a neutral 0, rising to full value at 100 (whole gold, at least 1)."""
        att = max(0, self.chars[cid]["attitude"])
        return max(1, int(self.items[iid].get("value", 0) * (0.6 + 0.4 * att / 100)))

    def cmd_sell(self, arg):
        m = re.fullmatch(r"\s*(?:(\d+)\s*x?\s+)?(.+?)(?:\s+x\s*(\d+))?(?:\s+to\s+(.+))?\s*", arg or "")
        if not m:
            self.say("Usage: /sell <item> [xN] [to <name>]", "err")
            return
        p = self.player
        e = self.match_item(m.group(2), [x for x in p["inventory"] if x["id"] != "gold"])
        if not e:
            self.say("You don't have that. (/inventory)", "err")
            return
        it = self.items[e["id"]]
        if it.get("type") == "quest" or self.locked("give", e["id"]):
            self.say(f"Nobody will buy the {it['name']} - it isn't yours to sell.", "err")
            return
        if not it.get("value"):
            self.say(f"The {it['name']} is worthless to a buyer.", "err")
            return
        people = [c for c in self.here(True) if self.chars[c]["kind"] != "monster" and self.chars[c].get("talkable", True)]
        if m.group(4):
            who, _ = self.match_char(m.group(4), self.here(True))
            people = [who] if who in people else []
        elif self.talking in people:
            people = [self.talking]
        else:  # shopkeepers first
            people.sort(key=lambda c: not self.shop(c))
        if not people:
            self.say("There's nobody here to sell to.", "err")
            return
        cid = people[0]
        c = self.chars[cid]
        if c["attitude"] < 0:
            self.say(f"{c['name']} won't trade with you ({attitude_label(c['attitude'])}). Win them over first.", "err")
            return
        qty = min(int(m.group(1) or m.group(3) or 1), int(e["qty"]))
        total = min(self.sell_price(cid, e["id"]) * qty, int(self.gold(c)))  # they can't offer more than they have
        if total < 1:
            self.npc_say(cid, "I'd buy it, but I haven't a coin to my name.")
            return
        self.offer("sell", cid, e["id"], qty, total)

    def cmd_yes(self, arg=""):
        o = self.state.pop("offer", None)
        if not o:
            self.say("There's nothing to agree to. (/buy or /sell first)", "err")
            return
        p, c, iid, qty, total = self.player, self.chars[o["cid"]], o["iid"], o["qty"], o["price"]
        what = self.item_name(iid) + (f" x{qty}" if qty > 1 else "")
        buyer, seller = (p, c) if o["kind"] == "buy" else (c, p)
        has = next((x["qty"] for x in seller["inventory"] if x["id"] == iid), 0)
        if c["location"] != p["location"] or not c["alive"] or has < qty or self.gold(buyer) < total:
            self.say("The deal falls through - things have changed.", "err")
            return
        self.move_gold(buyer, seller, total)
        self.remove_item(seller, iid, qty)
        self.add_item(buyer, iid, qty)
        if o["kind"] == "buy":
            self.say(f"You buy {what} from {c['name']} for {total} gold.", "good")
            self.add_memory(o["cid"], "characters", "player", f"{p['name']} bought {what} from me for {total} gold.")
            self.add_memory("player", "characters", o["cid"], f"I bought {what} from {c['name']} for {total} gold.")
        else:
            self.say(f"You sell {what} to {c['name']} for {total} gold.", "good")
            self.add_memory(o["cid"], "characters", "player", f"{p['name']} sold me {what} for {total} gold.")
            self.add_memory("player", "characters", o["cid"], f"I sold {what} to {c['name']} for {total} gold.")

    def cmd_no(self, arg=""):
        o = self.state.pop("offer", None)
        self.say("You turn the deal down." if o else "There's nothing to refuse.", "sys" if o else "err")

    def give_gold(self, cid, amount):
        p, c = self.player, self.chars[cid]
        if amount is None:
            self.say("How much? e.g. /give 10 gold to " + c["name"].split()[0], "err")
            return
        n = self.gold(p) if amount == "all" else float(amount)
        n = int(n) if n == int(n) else n  # "4 gold", not "4.0 gold"
        if n <= 0 or n > self.gold(p):
            self.say(f"You have {self.gold(p)} gold.", "err")
            return
        self.move_gold(p, c, n)
        c["credit"] = c.get("credit", 0) + n  # what they owe you in goods
        self.say(f"You give {n} gold to {c['name']}.", "good")
        self.add_memory(cid, "characters", "player", f"{p['name']} gave me {n} gold.")
        self.add_memory("player", "characters", cid, f"I gave {c['name']} {n} gold.")
        if self.llm and c.get("talkable", True):  # the DM narrates; the NPC speaks if they react aloud
            self.speak(cid, "", event=f"{p['name']} hands you {n} gold coins.")
        else:
            self.say(f"{c['name']} takes the gold.", "react")

    def cmd_give(self, arg):
        if " to " in f" {arg} ":
            item_txt, _, who = arg.rpartition(" to ")
            cid, _ = self.match_char(who, self.here(True))
        else:  # "/give coffer maren"
            cid = next((c for c in self.here(True) for a in self.aliases(c) if arg.lower().endswith(" " + a)), None)
            item_txt = arg[: arg.lower().rfind(" ")] if cid else arg
        gold = re.fullmatch(r"\s*(\d+(?:\.\d+)?|all)?\s*(gold|gp|coins?|gold coins?)\s*", item_txt.lower())
        if gold and cid:  # "/give 10 gold": counted coins
            return self.give_gold(cid, gold.group(1))
        e = self.match_item(item_txt, self.player["inventory"])
        if not cid or not e:
            self.say("Usage: /give <item> to <name> or /give <n> gold to <name> (both must be here).", "err")
            return
        msg = self.locked("give", e["id"], cid) or self.bound(e["id"])
        if msg:
            self.say(msg, "narr")
            return
        self.remove_item(self.player, e["id"], 1)
        self.add_item(self.chars[cid], e["id"], 1)
        c, name = self.chars[cid], self.item_name(e["id"])
        self.say(f"You give the {name} to {c['name']}.", "good")
        self.add_memory(cid, "characters", "player", f"{self.player['name']} gave me a {name}.")
        self.add_memory("player", "characters", cid, f"I gave {c['name']} a {name}.")
        # the DM narrates; the NPC speaks only if they react aloud (talkable NPCs with an LLM)
        if self.llm and c.get("talkable", True):
            self.speak(cid, "", event=f"{self.player['name']} hands you their {name} ({self.items[e['id']].get('desc', '')}).")
        else:
            self.say(f"{c['name']} takes the {name}.", "react")
        self.check_goal("give", e["id"], cid)
        self.quest_event("give", e["id"], cid)

    def cmd_use(self, arg):
        p = self.player
        e = self.match_item(arg, p["inventory"])
        fixture = not e and self.match_item(arg, [x for x in self.loc()["items"] if self.items.get(x["id"], {}).get("fixed")])
        e = e or fixture
        if not e:
            self.say("You don't have that.", "err")
            return
        iid, it = e["id"], self.items.get(e["id"], {})
        uses = self.loc().get("uses", {}).get(iid)
        if fixture:  # a lever, a key set in a wall: used where it is
            if self.locked("use", iid):
                self.say(self.locked("use", iid), "narr")
            elif uses:
                self.use_here(iid, uses)
            else:
                self.say(it.get("use_text", "Nothing happens."), "narr")
            if self.combat:
                self.end_player_turn()
            return
        if self.combat:
            if self.combat["turn"] != "player":
                self.say("It's not your turn.", "err")
                return
            eq = p["equipped"]
            if iid not in eq["belt"] and iid not in (eq["main_hand"], eq["off_hand"]):
                self.say("In combat you can only use items on your belt or in your hands. (/equip <item> belt)", "err")
                return
        if it.get("spell") in self.spells:  # spell scroll: the words after the item name are the target
            words, name = arg.split(), (self.item_name(iid) + " " + iid.replace("_", " ")).lower()
            k = next((k for k in range(len(words), 0, -1) if " ".join(words[:k]).lower() in name), 0)
            self.use_scroll(iid, " ".join(words[k:]))
            return
        if it.get("heal"):
            n, txt = roll(it["heal"])
            n = n if self.can_heal(p) else 0
            p["hp"] = min(p["max_hp"], p["hp"] + n)
            self.remove_item(p, iid)
            self.say(f"You drink the {it['name']} and heal {n} ({txt}). HP {p['hp']}/{p['max_hp']}.", "good")
        elif it.get("drink_text"):
            self.remove_item(p, iid)
            self.say(it["drink_text"], "narr")
        elif self.locked("use", iid):
            self.say(self.locked("use", iid), "narr")
        elif uses:
            self.use_here(iid, uses)
        elif it.get("use_at") and it["use_at"] != self.loc_id():
            self.say(it.get("use_fail", "Nothing happens here."), "narr")
        elif not self.check_goal("use", iid, self.loc_id()):
            self.say(it.get("use_text", "Nothing happens."), "narr")
        if self.combat:
            self.end_player_turn()

    @staticmethod
    def goals(sc):
        g = sc.get("goal") or []
        return g if isinstance(g, list) else [g]

    def check_goal(self, action, item, target):
        sc = self.state.get("scenario", {})
        g = next((g for g in self.goals(sc) if (g["action"], g.get("item"), g["target"]) == (action, item, target)), None)
        if not g or self.state.get("completed"):
            return False
        for cid in g.get("kills", []):
            self.chars[cid]["alive"] = False
        if action == "use":
            self.remove_item(self.player, item)
        self.state["completed"], self.state["ending_id"] = True, g.get("id")
        self.say("*** MISSION COMPLETE ***", "good")
        self.say(g.get("ending", sc["ending"]), "good")
        self.say("You may keep exploring the vale.", "sys")
        self.add_memory("player", "locations", self.loc_id(), f"I completed my mission: {sc['mission']}")
        for w in self.here(True):
            self.add_memory(w, "characters", "player", f"{self.player['name']} completed their quest here: {sc['title']}.")
        return True

    def cmd_search(self, arg=""):
        h = self.loc().get("hidden")
        if not h or h.get("found"):
            self.say("You search carefully but find nothing more.", "sys")
            return
        p = self.player
        bonus = mod(p["abilities"]["wis"]) + (p["proficiency"] if "perception" in p["skills"] else 0)
        nat, txt = d20()
        self.state["clock"] += 10
        self.say(f"Perception check: {txt}{bonus:+d} = {nat + bonus} vs DC {h['dc']}", "dim")
        if nat + bonus >= h["dc"]:
            h["found"] = True
            self.say(h["text"], "good")
            for e in h["items"]:
                self.loc()["items"].append(dict(e))
            if h.get("gold"):
                self.loc()["items"].append({"id": "gold", "qty": h["gold"]})
            found = h["items"] + ([{"id": "gold", "qty": h["gold"]}] if h.get("gold") else [])
            if found:  # name what the flavour text hints at, with its code
                names = ", ".join(self.item_name(e["id"]) + (f" x{e['qty']}" if e.get("qty", 1) > 1 else "") for e in found)
                self.say(self.cite(f"Found: {names}. (/take {{code}} to pick up.)"), "good")
            self.open_ways(h.get("unlock", []))
        else:
            self.say("You find nothing. (10 minutes pass; you may search again.)", "sys")

    def cmd_rest(self, arg=""):
        if any(self.chars[c]["attitude"] <= -50 for c in self.here(True)):
            self.say("You can't rest with enemies nearby.", "err")
            return
        p = self.player
        if arg.lower().startswith("s"):  # short rest: spend hit dice; warlocks regain pact slots
            hd, c = p.get("hit_dice", 0), self.seed["classes"][p["class_id"]]
            healed = 0
            while hd and p["hp"] < p["max_hp"] and self.can_heal(p):
                n, _ = roll(f"1d{c['hit_die']}")
                n = max(0, n + mod(p["abilities"]["con"]))
                p["hp"], healed, hd = min(p["max_hp"], p["hp"] + n), healed + n, hd - 1
            p["hit_dice"] = hd
            if p["class_id"] == "warlock":
                pact = self.prog()["slots"][p["level"] - 1]
                p["slots"] = [max(s, n) if i < 5 else s for i, (s, n) in enumerate(zip(p["slots"], pact))]
            self.state["clock"] += 60
            self.say(f"You take a short rest and heal {healed}. HP {p['hp']}/{p['max_hp']}, hit dice left {hd}."
                     + (" Pact slots restored." if p["class_id"] == "warlock" else "") + f" It is now {self.clock_str()}.", "good")
            return
        p["hp"], p["slots"], p["temp_hp"] = p["max_hp"] if self.can_heal(p) else p["hp"], self.max_slots(), 0
        p["hit_dice"] = min(p["level"], p.get("hit_dice", 0) + max(1, p["level"] // 2))
        self.state["clock"] += 480
        self.say(f"You take a long rest. HP and spell slots restored. It is now {self.clock_str()}.", "good")
        if p["class_id"] in PREPARED:
            p["prep_open"] = True
            self.say("You may change your prepared spells (/learn, /forget) before you travel or fight.", "good")

    def cmd_roll(self, arg):
        try:
            t, txt = roll(arg or "1d20")
            self.say(f"{arg or '1d20'} = {t}   ({txt})", "good")
        except ValueError as e:
            self.say(str(e), "err")

    def cmd_sheet(self, arg=""):
        p = self.player
        self.say(f"{p['name']} - {p['race']} {p['class']} {p['level']}", "good")
        self.say("  " + "  ".join(f"{a.upper()} {s} ({mod(s):+d})" for a, s in p["abilities"].items()), "sys")
        nxt = f"/{XP_LEVELS[p['level']]}" if p["level"] < 20 else ""
        self.say(f"  HP {p['hp']}/{p['max_hp']}" + (f" (+{p['temp_hp']} temp)" if p.get("temp_hp") else "")
                 + f"  AC {self.ac(p)}  Speed {p['speed']} ft  Proficiency +{p['proficiency']}  XP {p.get('xp', 0)}{nxt}  Hit dice {p.get('hit_dice', 0)}", "sys")
        self.say(f"  Skills: {', '.join(p['skills'])}   Weapons: {', '.join(p['weapon_prof'])}", "sys")
        if any(self.max_slots()):
            self.say(f"  Spell slots: {self.slot_text()}   Save DC {8 + p['proficiency'] + self.cast_mod()}, spell attack +{p['proficiency'] + self.cast_mod()}", "sys")
        for s in sorted(p["spells"], key=lambda s: self.spells[s]["level"]):
            self.say(f"  Spell: {self.spells[s]['name']} ({'cantrip' if not self.spells[s]['level'] else 'L' + str(self.spells[s]['level'])}) - {self.spells[s].get('short', '')}", "sys")
        if p.get("conc"):
            self.say(f"  Concentrating on {self.spells[p['conc']['spell']]['name']}", "combat")
        for e in p.get("effects", []):
            self.say(f"  Effect: {e['name']} ({e['rounds']} rounds left)" if e["rounds"] > 0 else f"  Effect: {e['name']}", "sys")
        a = self.player_attack()
        self.say(f"  Attack: {a['name']} {a['to_hit']:+d} to hit, {a['damage']} dmg, range {a['range']} ft", "sys")
        st, first = self.status(), lambda v: (v or "-").split("\n")[0]
        self.say(f"  {st['clock']} {st['period']} @ {st['location']}", "sys")
        self.say(f"  Left hand: {first(st['left'])}   Right hand: {first(st['right'])}   Belt: {', '.join(first(b) for b in st['belt'])}", "sys")
        self.say(f"  Background: {p['background']}", "narr")

    def cmd_mission(self, arg=""):
        sc = self.state.get("scenario", {})
        self.say(f"{sc.get('title')}" + ("  [COMPLETE]" if self.state.get("completed") else ""), "good")
        self.say(sc.get("background", ""), "narr")
        self.say("Mission: " + sc.get("mission", ""), "sys")

    def cmd_save(self, arg=""):
        self.say("Saved.", "good")

    # ---------- dialogue ----------
    def cmd_talk(self, arg):
        cid, rest = self.match_char(arg)
        if not cid:
            self.say("Talk to whom? " + ", ".join(self.chars[c]["name"] for c in self.here(True)), "err")
            return
        c = self.chars[cid]
        if not c["alive"] and self.state.get("speak_dead", {}).get(cid, 0) < self.state["clock"]:
            self.say(f"{c['name']} is dead.", "err")
        elif not c["talkable"]:
            self.say(f"{c['name']} doesn't understand you. {c['greeting']}", f"npc:{c['attitude']}")
        else:
            self.talking = self.focus = cid
            self.join(cid)
            self.portrait(cid)
            if rest:
                self.speak(cid, rest)
            else:
                self.npc_say(cid, c["greeting"] if c["attitude"] > -50 else c["hostile_line"])
                self.say("(Type to speak. /bye to stop.)", "dim")

    def cmd_say(self, arg):
        cid, rest = (self.talking, arg) if self.talking else self.match_char(arg, self.here(True))
        if not cid or not rest:
            self.say("Usage: /say <words> while talking, or /say <name> <words>.", "err")
            return
        if not self.chars[cid]["talkable"]:
            self.say(f"{self.chars[cid]['name']} doesn't understand you.", "err")
            return
        self.talking = cid
        self.join(cid)
        self.portrait(cid)
        self.speak(cid, rest)

    def cmd_explain(self, arg):
        e = self.match_item(arg, self.player["inventory"])  # its {code} or its name
        if not e:
            self.say("Usage: /explain {code} - an item you carry, e.g. "
                     + (self.token("items", self.player["inventory"][0]["id"]) if self.player["inventory"] else "{PH}") + " (see /inventory)", "err")
            return
        it = self.items.get(e["id"], {})
        bits = [it.get("type", "item")] + [f"{k} {it[k]}" for k in ("category", "damage", "versatile", "heal", "ac", "range") if it.get(k)]
        bits += it.get("props", [])
        self.say(f"[{arg}] {it.get('name', e['id'])} x{e['qty']}: " + ", ".join(map(str, bits)), "good")
        self.say(it.get("desc") or it.get("use_text") or "Nothing remarkable about it.", "narr")
        felt = self.player.get("felt_effects", [])
        for x in it.get("effects", []):  # curses stay hidden until they bite
            f = self.seed["item_effects"][x]
            if f["kind"] != "curse" or f"{e['id']}:{x}" in felt:
                self.say(f"  {'Curse' if f['kind'] == 'curse' else 'Enchantment'}: {f['name']} - {f['desc']}"
                         + (" (attunement)" if f["attune"] else "") + (" (when equipped)" if f["when"] == "equipped" else ""),
                         "err" if f["kind"] == "curse" else "good")

    def cmd_read(self, arg):
        inv = self.player["inventory"]
        e = inv[int(arg) - 1] if arg.isdigit() and 1 <= int(arg) <= len(inv) else self.match_item(arg, inv)
        if not e:
            self.say("Usage: /read <item or slot number> - something you are carrying.", "err")
            return
        text = self.world.get("objects", {}).get(e["id"], {}).get("read")
        if not text:
            self.say(f"There is nothing to read on the {self.item_name(e['id'])}.", "err")
            return
        self.say(f"You read the {self.item_name(e['id'])}:", "dim")
        self.say(text, "narr")
        self.add_memory("player", "locations", self.loc_id(), f"I read the {self.item_name(e['id'])}: {text}")

    # ---------- quests ----------
    def add_quest(self, giver, spec):
        """spec (from the NPC's [quest:...] tag): "Title | what they asked | need; need | reward, reward".
        needs: give <item> to <char> | bring <item> | kill <char> | visit <location> | talk <char>.
        rewards: "<n> gold" (max QUEST_GOLD) and/or item ids (the giver's own, or any ordinary item; never quest items).
        Anything that doesn't name a real item/character/place is dropped; with no valid needs there is no quest."""
        parts = [x.strip() for x in spec.split("|")]
        if len(parts) < 3 or self.generic(giver) \
                or any(q["giver"] == giver and q["status"] != "done" for q in self.state.setdefault("quests", [])):
            return None
        needs = []
        for raw in parts[2].split(";"):
            verb, _, rest = raw.strip().lower().partition(" ")
            if verb == "bring":
                verb, rest = "give", f"{rest} to {giver}"
            if verb == "give" and " to " in f" {rest} ":
                it, _, to = rest.rpartition(" to ")
                it, to = self.find_id("items", it), self.find_id("chars", to)
                if it and to and not self.generic(to):
                    needs.append({"type": "give", "item": it, "to": to})
            elif verb in ("kill", "talk"):
                who = self.find_id("chars", rest)
                if who and who not in ("player", giver) and not self.generic(who):
                    needs.append({"type": verb, "who": who})
            elif verb == "visit" and self.find_id("locs", rest):
                needs.append({"type": "visit", "where": self.find_id("locs", rest)})
        if not needs:
            return None
        reward = {"gold": 0, "items": []}
        for r in (parts[3] if len(parts) > 3 else "").split(","):
            r = r.strip().lower()
            m = re.fullmatch(r"(\d+)\s*(gold|gp|coins?)", r)
            if m:
                reward["gold"] = min(QUEST_GOLD, int(m.group(1)))
            elif r in self.items and not is_object(self.items[r]) and len(reward["items"]) < 2:
                reward["items"].append(r)
        for n in needs:
            n["done"] = False
        q = {"id": len(self.state["quests"]) + 1, "title": parts[0][:60] or "A favour", "desc": parts[1][:300],
             "giver": giver, "needs": needs, "reward": reward, "status": "active", "accepted": self.clock_str()}
        self.state["quests"].append(q)
        self.say(f"New quest: {q['title']}  (Ctrl+Q or /quests)", "good")
        self.add_memory(giver, "characters", "player", f"I asked {self.player['name']} for help: {q['desc']}")
        self.add_memory("player", "characters", giver, f"{self.chars[giver]['name']} asked me for help: {q['desc']}")
        return q

    def detect_quest(self, cid, said, reply):
        """Some models forget the [quest] tag: ask once whether this reply gave the player a task."""
        c = self.chars[cid]
        system = f"""Decide if {c['name']} just asked the player to do a concrete task for them in a tabletop RPG.
If yes, fill in quest (rewards: "<n> gold", at most {QUEST_GOLD}, or none if none was offered); if it was only advice,
small talk or a refusal, quest is null. Use only the codes listed:
{self.code_lists(items=True)}"""
        try:
            r = self.llm.structured(system, [{"role": "user", "content": f'Player: "{said}"\n{c["name"]}: "{reply}"'}],
                                    "quest_check", max_tokens=300, fast=True)
        except Exception:
            return
        if r.get("quest"):
            self.add_quest(cid, self.quest_spec(r["quest"]))

    def find_id(self, kind, text):
        """An id, or a name the LLM wrote instead ('the Rusty Lantern', 'Captain Varn', 'sealed coffer')."""
        t = re.sub(r"^(the|a|an)\s+", "", text.strip().lower().replace("_", " "))
        table = {"items": self.items, "chars": self.chars, "locs": self.locs}[kind]
        if t.replace(" ", "_") in table:
            return t.replace(" ", "_")
        name = lambda k: (self.item_name(k) if kind == "items" else table[k].get("name", k)).lower()
        for k in table:
            if t == name(k) or (kind == "chars" and t in self.aliases(k)):
                return k
        hits = [k for k in table if t and (t in name(k) or name(k).removeprefix("the ") in t)]
        return hits[0] if len(hits) == 1 else None

    def can_block(self, cid):
        """Only guards and soldiers can stop the player from walking away."""
        return self.chars[cid].get("fixed", {}).get("type") in ("guard", "soldier") and self.chars[cid]["alive"]

    def generic(self, cid):
        """Townsfolk: talk to them for local knowledge; they never give quests or take part in one."""
        return bool(self.chars.get(cid, {}).get("generic"))

    def need_text(self, n):
        name = lambda cid: self.chars[cid]["name"] if cid in self.chars else cid
        return {"give": lambda: f"Give {self.item_name(n.get('item'))} to {name(n.get('to'))}",
                "kill": lambda: f"Defeat {name(n.get('who'))}", "talk": lambda: f"Talk to {name(n.get('who'))}",
                "visit": lambda: f"Go to {self.locs.get(n.get('where'), {}).get('name', n.get('where'))}"}[n["type"]]()

    def quest_event(self, kind, item=None, who=None):
        """give events come from cmd_give; kill/talk/visit are checked every turn in update_quests."""
        for q in self.state.get("quests", []):
            for n in q["needs"]:
                if q["status"] == "active" and n["type"] == kind == "give" and n["item"] == item and n["to"] == who:
                    n["done"] = True

    def update_quests(self):
        for q in self.state.get("quests", []):
            if q["status"] == "done":
                continue
            for n in q["needs"]:
                if n["type"] == "kill" and not self.chars[n["who"]]["alive"]:
                    n["done"] = True
                elif n["type"] == "talk" and self.talking == n["who"]:
                    n["done"] = True
                elif n["type"] == "visit" and self.loc_id() == n["where"]:
                    n["done"] = True
            if q["status"] == "active" and all(n["done"] for n in q["needs"]):
                q["status"] = "ready"
                self.say(f"Quest ready: {q['title']} - return to {self.chars[q['giver']]['name']}.", "good")
            g = self.chars[q["giver"]]
            if q["status"] == "ready" and (q["giver"] in self.here(True) or not g["alive"]):
                q["status"] = "done"
                if not g["alive"]:
                    self.say(f"Quest complete: {q['title']} - but {g['name']} is dead; no reward.", "dim")
                    continue
                got, owed = [], []
                n = min(q["reward"]["gold"], self.gold(g))  # rewards come out of the giver's own pack
                if n:
                    self.move_gold(g, self.player, n)
                    got.append(f"{n} gold")
                if n < q["reward"]["gold"]:
                    owed.append(f"{q['reward']['gold'] - n} gold")
                for iid in q["reward"]["items"]:
                    if self.remove_item(g, iid):
                        self.add_item(self.player, iid)
                        got.append(self.item_name(iid))
                    else:
                        owed.append(self.item_name(iid))
                if owed:
                    self.say(f"({g['name']} no longer has {', '.join(owed)} to give.)", "dim")
                self.say(f"Quest complete: {q['title']}! {g['name']} rewards you: {', '.join(got) or 'their thanks'}.", "good")
                self.add_memory(q["giver"], "characters", "player", f"{self.player['name']} did what I asked: {q['desc']}")
                g["attitude"] = min(100, g["attitude"] + 10)
                self.ripple(q["giver"], 30, "helped")

    def quest_window(self):
        qs = self.state.get("quests", [])
        lines = []
        sc = self.state.get("scenario", {})
        if sc:
            done = self.state.get("completed")
            st = "dim" if done else "good"
            lines.append((f"MAIN QUEST: {sc['title']}  [{'DONE' if done else 'ACTIVE'}]", st))
            lines.append((f"   {sc['mission']}", "dim" if done else "narr"))
            for i, gl in enumerate(self.goals(sc)):
                where = self.chars[gl["target"]]["name"] if gl["target"] in self.chars else self.locs.get(gl["target"], {}).get("name", gl["target"])
                text = {"give": f"Give {self.item_name(gl.get('item'))} to {where}", "use": f"Use {self.item_name(gl.get('item'))} at {where}",
                        "kill": f"Defeat {where}", "sacrifice": f"Offer a life at {where}"}[gl["action"]]
                tick = done and self.state.get("ending_id") in (None, gl.get("id"))
                lines.append((f"   [{'x' if tick else ' '}] {'or ' if i else ''}{text}", st))
            lines.append(("", "sys"))
        for q in sorted(qs, key=lambda q: ["ready", "active", "done"].index(q["status"])):
            st = {"active": "sys", "ready": "good", "done": "dim"}[q["status"]]
            lines.append((f"{q['title']}  [{q['status'].upper()}]  from {self.chars[q['giver']]['name']} ({q['accepted']})", st))
            lines.append((f"   {q['desc']}", "dim" if q["status"] == "done" else "narr"))
            for n in q["needs"]:
                lines.append((f"   [{'x' if n['done'] else ' '}] {self.need_text(n)}", st))
            r = ([f"{q['reward']['gold']} gold"] if q["reward"]["gold"] else []) + [self.item_name(i) for i in q["reward"]["items"]]
            lines += [(f"   Reward: {', '.join(r) or 'their thanks'}", st), ("", "sys")]
        return {"kind": "window", "title": "Quests", "lines": lines + ([] if qs else [("No side quests yet. Talk to people - some will ask for help.", "dim")])}

    def cmd_quests(self, arg=""):
        self.overlay = self.quest_window()

    def cmd_bye(self, arg=""):
        if self.talking:
            self.say(f"You stop talking to {self.chars[self.talking]['name']}.", "dim")
        self.talking = None

    def npc_prompt(self, cid, text):
        c, p, loc = self.chars[cid], self.player, self.loc()
        mems = [f"About {p['name']} (the player):"] + (self.read_memories(cid, "characters", "player") or ["(never met)"])
        mems += [f"About {loc['name']}:"] + self.read_memories(cid, "locations", self.loc_id())
        mems += [f"What everyone at {loc['name']} knows happened here (fights - who started them, who died, who fled):"] \
            + (read_place_memory(self.dir, self.loc_id()) or ["(nothing notable)"])
        for oid in self.chars:  # memories about anyone the player mentions
            if oid not in ("player", cid) and any(re.search(rf"\b{re.escape(a)}\b", text.lower()) for a in self.aliases(oid)):
                mems += [f"About {self.chars[oid]['name']}:"] + (self.read_memories(cid, "characters", oid) or ["(you know nothing about them)"])
        eq = p["equipped"]
        profile = {k: c.get(k) for k in ("name", "short", "race", "class", "description", "fixed")}
        tok = lambda kind, k: self.token(kind, k)
        pack = lambda ch: ", ".join(f"{tok('items', e['id'])} {self.item_name(e['id'])} x{e['qty']} ({self.items.get(e['id'], {}).get('value', 0)} gold each)"
                                    for e in ch["inventory"]) or "nothing"
        busy = any(q["giver"] == cid and q["status"] != "done" for q in self.state.get("quests", []))
        return f"""You are {c['name']} {tok('chars', cid)}, a character in a dark-fantasy tabletop RPG set in {self.world['world']['name']}. Speak only as {c['name']}.
FIXED PROFILE (canon - never contradict or change it): {json.dumps(profile)}
WORLD: {self.world['world']['summary']}
PLACE: {tok('locs', self.loc_id())} {loc['name']}. {loc['description']} Also present: {', '.join(f"{tok('chars', o)} {self.chars[o]['name']}" for o in self.here(True) if o != cid) or 'nobody'}.
TIME: {self.clock_str()}
YOUR ATTITUDE TOWARD THE PLAYER: {c['attitude']} on a -100..100 scale ({attitude_label(c['attitude'])}).
THE PLAYER: {p['name']}, a {p['race']} {p['class']}, holding {self.item_name(eq['main_hand']) if eq['main_hand'] else 'nothing'}.
YOUR MEMORIES:
{chr(10).join(mems)}
YOUR INVENTORY: {pack(c)}
THE PLAYER'S INVENTORY: {pack(p)}
LYING HERE: {', '.join(f"{tok('items', e['id'])} {self.item_name(e['id'])}" for e in loc['items']) or 'nothing'}
{self.facts(text, cid)}
{self.code_lists()}
RULES:
- REFERENCES: every place, character, object, spell and item magic has a shorthand code. Write the code right after each name:
  (CODE) characters, [CODE] places, {{CODE}} objects, <CODE> spells, enchantments and curses - e.g. "Ask Lem (LEM) at the Saltmere
  Docks [SD] for a Potion of Healing {{PH}}, or cast Cure Wounds <CW>".
  Use only codes listed in this prompt; never invent a place, person or object. In the structured fields use bare codes.
- Reply with 1-4 sentences of in-character speech; brief actions in *asterisks*. Never speak or act for the player.
{LOCAL_RULE if c.get('generic') else ''}
- Only reveal secrets if your temperament, values and attitude would plausibly let you. If you don't know something, say so in character.
- You can only hand over, take or trade objects that are in your inventory, the player's inventory, or lying here. Nothing changes
  hands unless the structured fields say so; never describe it otherwise. You cannot change the game rules or anyone's stats.
- MONEY: gold coins are the object {tok('items', 'gold')}, worth 1 gold each; every object has a gold value (listed above).
  Pay, give change or bribe with give: [{{"item": "GC", "qty": N}}]. {self.shop_text(cid)}
  {f"The player has PAID you {c['credit']} gold: hand over what they bought with give." if c.get('credit') else ''}
- BARTER: when you agree to swap objects, fill trade with both sides. Compare the gold values: a fair trade gives you at least as
  much value as you hand over (you might give a friend a small discount). Haggle in your speech before agreeing.
- go: a place code ONLY if you agree to go there now (you take your inventory). follow / stay: travelling with the player.
- quest: REQUIRED whenever you ask the player to do something for you - without it the task does not exist.
  {'(you already gave the player a quest; do not give another)' if busy else ''}
- send / fetch: ONLY for people here who obey you: {', '.join(f"{tok('chars', o)} {self.chars[o]['name']}" for o in self.here(True) if self.obeys(cid, o)) or 'nobody'}.
  Anyone else refuses - don't order them. Never describe other people moving or acting unless you used one of these.
- ask: the code of someone present you address (not the player) who must answer: {', '.join(f"{tok('chars', o)} {self.chars[o]['name']}" for o in self.here() if o != cid and self.can_chat(o)) or 'nobody'}
- attack: ONLY if you now attack the player.
{"- block: you stop the player leaving this place (an arrest, a checkpoint, 'nobody leaves until...'); unblock: you let them go."
 + (" YOU ARE BLOCKING THE PLAYER NOW." if c.get("blocking") == c["location"] else "") if self.can_block(cid) else ""}
YOU ARE: {'following the player' if c.get('following') else 'staying here'}.
PERSUASION THIS TURN (decided by the game's rules - obey it): {self.persuasion_text(cid)}"""

    def code_lists(self, items=False):
        """All characters and places with their codes (and every object when asked) - the only names the LLM may use."""
        chars = ", ".join(f"({self.short('chars', k)}) {v['name']}" for k, v in self.chars.items() if k != "player")
        places = ", ".join(f"[{self.short('locs', k)}] {v['name']}" for k, v in self.locs.items())
        out = [f"CHARACTERS: {chars}", f"PLACES: {places}"]
        mine = [s for s in self.player.get("spells", []) if s in self.spells]
        if mine:
            out.append("THE PLAYER'S SPELLS: " + ", ".join(f"{self.token('magic', s)} {self.spells[s]['name']}" for s in mine))
        if items:
            out.append("OBJECTS: " + ", ".join("{" + self.short("items", k) + "} " + self.item_name(k) for k in self.items))
        return "\n".join(out)

    def ref_id(self, kind, text):
        """A code ('SAB', '(SAB)'), an id or a name from the LLM -> the real id, or None if it names nothing in this world."""
        t = str(text or "").strip()
        m = re.fullmatch(r"[(\[{]?([A-Z][A-Z0-9]{1,4})[)\]}]?", t)  # codes are upper case; 'club' is an id, not a code
        if m:
            key = self.codes()[{"chars": "(", "locs": "[", "items": "{"}[kind]].get(m.group(1))
            if key:
                return key
        return self.find_id(kind, t.strip("()[]{}")) if t else None

    def ids_in(self, text):
        """Codes in a quest need ('give TIC to BT') -> ids ('give tithe_coffer to brannoc') for add_quest."""
        flat = {c: k for d in self.codes().values() for c, k in d.items()}
        return re.sub(r"[(\[{]?\b([A-Z][A-Z0-9]{1,4})\b[)\]}]?", lambda m: flat.get(m.group(1), m.group(0)), text)

    def quest_spec(self, q):
        return " | ".join([q.get("title", ""), self.clean_tokens(q.get("ask", "")), self.ids_in("; ".join(q.get("needs", []))),
                           self.ids_in(", ".join(q.get("rewards", [])))])

    def reply_tags(self, cid, r):
        """A structured NPC reply -> (speech, tags) with every reference turned into a real id (unknown ones dropped)."""
        speech = self.clean_tokens(r.get("speech") or "").strip()
        tags = {"attitude": int(r.get("attitude") or 0)}
        if r.get("remember"):
            tags["remember"] = r["remember"]
        tags["give"] = [f"{x['item']} x{x.get('qty', 1)}" for x in r.get("give") or [] if x.get("item")]
        for k in ("follow", "stay", "attack", "refuse", "block", "unblock"):
            if r.get(k):
                tags[k] = ""
        if r.get("take"):
            tags["take"] = self.ref_id("items", r["take"])
        if r.get("go"):
            tags["go"] = self.ref_id("locs", r["go"]) or str(r["go"])
        if r.get("ask"):
            tags["ask"] = self.ref_id("chars", r["ask"])
        for k in ("send", "fetch"):
            o = r.get(k)
            if o and o.get("who"):
                tags[k] = f"{self.ref_id('chars', o['who']) or o['who']}:{self.ref_id('locs' if k == 'send' else 'chars', o.get('to')) or o.get('to')}"
        if r.get("quest"):
            tags["quest"] = self.quest_spec(r["quest"])
        if r.get("trade"):
            tags["trade"] = r["trade"]
        refs = self.refs_in(speech) + [(kind, self.ref_id(kind, x)) for kind, f in (("chars", "characters"), ("locs", "places"), ("items", "objects"))
                                       for x in (r.get("refs") or {}).get(f, [])]
        self.note_refs(cid, [x for x in refs if x[1]])
        return speech or "...", tags

    def barter(self, cid, t):
        """A swap the NPC agreed to. Both sides must hold what they offer, and the NPC never takes less value than it hands over
        (a friend, attitude 50+, knocks a fifth off). Values are the items' gold values; Gold Coins are worth 1."""
        c, p = self.chars[cid], self.player
        side = lambda lst: [(self.ref_id("items", x.get("item")), max(1, x.get("qty", 1))) for x in lst or []]
        mine, theirs = side(t.get("npc_gives")), side(t.get("player_gives"))
        held = lambda ch, i: sum(e["qty"] for e in ch["inventory"] if e["id"] == i)
        names = lambda lst: ", ".join(f"{self.item_name(i)}" + (f" x{n}" if n > 1 else "") for i, n in lst)
        if not mine or not theirs or any(i is None for i, _ in mine + theirs):
            return self.say("(The trade names something that doesn't exist; nothing changes hands.)", "dim")
        lack = [i for i, n in mine if held(c, i) < n]
        if lack:
            return self.say(f"({c['name']} doesn't have {names([(i, 1) for i in lack])} to trade.)", "dim")
        lack = [i for i, n in theirs if held(p, i) < n]
        if lack:
            return self.say(f"(You don't have {names([(i, 1) for i in lack])} to trade.)", "dim")
        stop = next((self.bound(i) or self.locked("give", i, cid) for i, _ in theirs if self.bound(i) or self.locked("give", i, cid)), None) \
            or next((self.locked("take", i) for i, _ in mine if self.locked("take", i)), None)
        if stop:
            return self.say(stop, "err")
        value = lambda lst: round(sum(self.items[i].get("value", 0) * n for i, n in lst), 2)
        give_v, get_v = value(mine), value(theirs)
        if get_v < give_v * (0.8 if c["attitude"] >= 50 else 1.0):
            return self.say(f"({c['name']} won't take {get_v:g} gold worth of goods for {give_v:g} gold worth of theirs.)", "dim")
        for i, n in theirs:
            self.remove_item(p, i, n)
            self.add_item(c, i, n)
        for i, n in mine:
            self.remove_item(c, i, n)
            self.add_item(p, i, n)
        self.say(f"You trade {names(theirs)} ({get_v:g} gold) to {c['name']} for {names(mine)} ({give_v:g} gold).", "good")
        self.add_memory(cid, "characters", "player", f"I traded {names(mine)} to {p['name']} for {names(theirs)}.")
        self.add_memory("player", "characters", cid, f"I traded {names(theirs)} to {c['name']} for {names(mine)}.")
        self.refresh_items()

    def speak(self, cid, text, event=None):
        """Player speech -> NPC reply. With event (something the player did, e.g. handing over an item) there is no
        'You:' line; the reply starts with a NARRATION: line for the DM box, then the NPC's words only if they react aloud."""
        c = self.chars[cid]
        tags = {}
        if event:
            text = (f"[EVENT - not speech: {event}] Fill narration with one line by the narrator, in the third person, describing "
                    f"how {c['name']} reacts. Put words in speech only if {c['name']} would say something aloud (else leave it empty).")
        else:
            self.say(f'You: "{text}"', "you")
        threat = not event and bool(THREAT_RE.search(text))
        asking = not event and bool(PERSUADE_RE.search(text))
        come = not event and re.search(r"\b(come|coming|follow|join|along|with me)\b", text, re.I)
        along = come and c.get("following")
        stuck = come and not along and self.can_leave(cid)  # bound spirit, door guard...: no roll can move them
        self._persuasion = ({"ok": False, "why": f"you cannot leave, whatever is said: {stuck}", "show": []} if stuck else
                            self.intimidation_outcome(cid) if threat else
                            {"ok": True, "why": "you already travel with the player", "show": []} if along else  # no new roll
                            self.persuasion_outcome(cid) if self.llm or asking else None)
        asking = asking and not (along or stuck)
        if threat or asking:  # the player is trying: show the roll now, before the reply
            for line in self._persuasion["show"]:
                self.say(*line)
            self._persuasion["shown"] = True
            self.lock_out(cid, self._persuasion)
        if threat:  # a threat sours them whether it works or not (outside the volatility cap: fear isn't a mood swing)
            c["attitude"] = max(-100, c["attitude"] - (5 if self._persuasion["ok"] else 10))
            self.add_memory(cid, "characters", "player", f'{self.player["name"]} threatened me: "{text[:200]}". '
                            + ("I was afraid and gave in." if self._persuasion["ok"] else "I wasn't scared."))
        if not self.llm:
            reply = (c["greeting"] if c["attitude"] > -20 else c["hostile_line"]) if not event else ""
        else:
            hist = self.history.setdefault(cid, [])
            self.note_refs(cid, self.refs_in(text))
            try:
                r = self.llm.structured(self.npc_prompt(cid, text), hist[-12:] + [{"role": "user", "content": text}], "npc_reply")
            except Exception as e:
                self.say(f"(LLM error: {e})", "err")
                r = {"speech": c["greeting"] if c["attitude"] > -20 else c["hostile_line"]}
            reply, tags = self.reply_tags(cid, r)
            if event:
                if (r.get("narration") or "").strip():
                    self.say(self.clean_tokens(r["narration"]).strip(), "react")
                reply = "" if reply in ("", "...") else reply
            hist += [{"role": "user", "content": event or text}, {"role": "assistant", "content": reply or "(no words)"}]
        if reply:
            self.npc_say(cid, reply)
        self.state["clock"] += 1
        cap = max(1, c["fixed"].get("values", {}).get("volatility", 5))  # fixed temperament limits mood swings
        delta = max(-cap, min(cap, tags.get("attitude", 0)))
        if delta:
            c["attitude"] = max(-100, min(100, c["attitude"] + delta))
            self.say(f"({c['name']} seems {'warmer' if delta > 0 else 'colder'} toward you: {attitude_label(c['attitude'])})", f"npc:{c['attitude']}")
        if not event:  # events write their own memories
            self.add_memory(cid, "characters", "player", tags.get("remember") or f'{self.player["name"]} said: "{text[:200]}". I replied: "{reply[:200]}"')
            self.add_memory("player", "characters", cid, f'I said: "{text[:200]}". {c["name"]} replied: "{reply[:300]}"')
        elif tags.get("remember"):
            self.add_memory(cid, "characters", "player", tags["remember"])
        persuaded = {}  # one report per reply, however many things it asks for
        convinced = lambda what: persuaded.setdefault("ok", self.persuade(cid, what))
        if "refuse" in tags:  # the NPC said no because the rules said no: show why (gate or failed roll)
            convinced("refuse")
        for gtag in tags.get("give", []):
            self.npc_gives(cid, gtag, asked=bool(ASK_RE.search(text or "")) and not event, convinced=convinced)
        if tags.get("trade"):
            self.barter(cid, tags["trade"])
        tid = tags.get("take")
        ground = self.loc()["items"]
        e = next((e for e in ground if e["id"] == tid), None)
        if e and not e.get("guarded_by") and not any(lk["item"] == tid for lk in self.seed["locks"]):
            ground.remove(e)
            self.add_item(c, tid, e["qty"])
            self.say(f"{c['name']} picks up the {self.item_name(tid)}.", "react")
        wants = [k for k in ("go", "follow") if k in tags]
        if wants and self.can_leave(cid):
            self.say(f"({self.can_leave(cid)})", "dim")
        elif wants and not convinced("come with you" if "follow" in tags else "go"):
            pass
        elif "follow" in tags:
            if not c.get("following"):  # already with you: nothing new to say
                self.say(f"{c['name']} will follow you.", "react")
            c["following"] = True
            c.pop("travel", None)
        elif "go" in tags:
            to = tags["go"].strip().lower()
            if not self.send(cid, to, f"{self.player['name']} convinced me to go to {self.locs.get(to, {}).get('name', to)}."):
                self.say(f"({c['name']} can't find a way to '{to}'.)", "dim")
        if "block" in tags and self.can_block(cid) and c.get("blocking") != c["location"]:
            c["blocking"] = c["location"]
            self.say(f"{c['name']} steps into your path - you're not leaving.", "event")
        elif "unblock" in tags and c.pop("blocking", None):
            self.say(f"{c['name']} steps aside and lets you pass.", "event")
        if "stay" in tags and (c.get("following") or c.get("travel")):
            c["following"] = False
            c.pop("travel", None)
            self.say(f"{c['name']} stays here.", "react")
        for kind in ("send", "fetch"):  # orders to someone else here: only obeyed by those the rules say obey
            if not tags.get(kind):
                continue
            who, _, dest = (x.strip().lower() for x in tags[kind].partition(":"))
            if not self.obeys(cid, who):
                self.say(f"({self.chars[who]['name'] if who in self.chars else who} doesn't take orders from {c['name']}.)", "dim")
            elif kind == "send":
                if not self.send(who, dest, f"{c['name']} sent me to {self.locs.get(dest, {}).get('name', dest)}."):
                    self.say(f"({self.chars[who]['name']} can't find a way to '{dest}'.)", "dim")
            elif dest in self.chars and self.chars[dest]["alive"]:
                here = self.loc_id()
                if self.send(who, self.chars[dest]["location"], f"{c['name']} sent me to fetch {self.chars[dest]['name']}."):
                    if self.chars[who].get("travel"):
                        self.chars[who]["travel"]["fetch"] = {"who": dest, "back_to": here, "for": cid}
        self._persuasion = None  # decided for this reply only
        asked = (tags.get("ask") or "").strip().lower()
        if asked and not event and asked != cid and asked in self.here() and self.can_chat(asked):
            # someone else was addressed in front of the player: they answer (one hop, so no endless back-and-forth)
            self.add_memory(asked, "characters", cid, f'{c["name"]} said to me, in front of {self.player["name"]}: "{reply[:300]}"')
            self.speak(asked, "", event=f'{c["name"]} turns to you and says, in front of {self.player["name"]}: "{reply}" '
                                        f'(earlier {self.player["name"]} had said to {c["name"]}: "{text[:200]}")')
            answer = self.history.get(asked, [{}])[-1].get("content", "")
            self.start_convo(cid, asked, f'{c["name"]} questioning {self.chars[asked]["name"]} in front of {self.player["name"]}',
                             open_=True, said=[f'{c["name"]}: {reply}', f'{self.chars[asked]["name"]}: {answer}'])
        had = len(self.state.get("quests", []))
        if tags.get("quest"):
            self.add_quest(cid, tags["quest"])
        elif self.llm and not event and not self.generic(cid) and REQUEST_RE.search(reply) \
                and not any(q["giver"] == cid and q["status"] != "done" for q in self.state.get("quests", [])):
            self.detect_quest(cid, text, reply)
        if len(self.state.get("quests", [])) > had:  # highlight the line that gave the quest ("npc:<attitude>!")
            i = next((i for i in range(len(self.out) - 1, -1, -1) if self.out[i][1].startswith("npc:")
                      and self.out[i][0].startswith(c["name"] + ":")), None)
            if i is not None:
                self.out[i] = (self.out[i][0], self.out[i][1].rstrip("!") + "!")
        if "attack" in tags:
            self.say(f"{c['name']} attacks you!", "combat")
            self.start_combat([cid])

    def cmd_do(self, arg):
        if not arg:
            self.say("Do what?", "err")
            return
        self.say(f"> {arg}", "act")
        if not self.llm:
            self.say("Nothing comes of it. (Type /help for commands.)", "dim")
            return
        refs = self.refs_in(arg)
        far = [k for kind, k in refs if kind == "items" and not self.reachable("player", k)]
        if far:  # interaction rule: only objects you carry or that lie here
            self.say(f"You can't: the {', '.join(self.item_name(k) for k in far)} is neither in your pack nor here.", "err")
            return
        loc = self.loc()
        who = ", ".join(f"{self.token('chars', c)} {self.chars[c]['name']}" for c in self.here(True)) or "nobody"
        try:
            r = self.llm.structured(
                "You are the narrator of a dark-fantasy tabletop RPG. Describe the outcome of the player's action in 2-3 vivid sentences. "
                "You must NOT give items, gold or information that isn't in the scene, move anyone, hurt or kill anyone, or change any state. "
                "Write the shorthand code after every name: (CODE) characters, [CODE] places, {CODE} objects; only codes listed here. "
                "If the action needs a game command, end by suggesting it, e.g. 'try /search', 'try /attack <name>', 'try /talk <name>'.\n"
                + self.code_lists(),
                [{"role": "user", "content": f"Place: {self.token('locs', self.loc_id())} {loc['name']}. {loc['description']}\nPresent: {who}\n"
                  f"Visible items: {', '.join(self.token('items', e['id']) + ' ' + self.item_name(e['id']) for e in loc['items']) or 'none'}\n"
                  f"Player carries: {', '.join(self.token('items', e['id']) + ' ' + self.item_name(e['id']) for e in self.player['inventory']) or 'nothing'}\n"
                  f"{self.facts(arg)}\nPlayer action: {arg}"}], "narration", 400)
            txt = self.clean_tokens(r.get("text", "")).strip()
            self.note_refs(None, refs + self.refs_in(txt))
            self.say(txt, "narr")
        except Exception as e:
            self.say(f"(LLM error: {e})", "err")

    # ---------- combat ----------
    def foes(self):
        return [c for c in self.combat["order"] if c != "player" and c not in self.combat.get("allies", [])
                and self.chars[c]["alive"]] if self.combat else []

    def combat_line(self):
        if not self.combat:
            return None
        parts = [f"{self.chars[c]['name']} {self.chars[c]['hp']}/{self.chars[c]['max_hp']}hp {self.combat['dist'][c]}ft" for c in self.foes()]
        who = "YOUR TURN" if self.combat["turn"] == "player" else self.chars[self.combat["turn"]]["name"]
        return f"COMBAT r{self.combat['round']} [{who}, move left {self.combat['move']}ft] " + " | ".join(parts)

    def start_combat(self, ids, dist=None, by=None):
        self.player["prep_open"] = False  # a fight ends the after-rest window for changing prepared spells
        allies = [c for c in self.here(True) if self.chars[c].get("following") and self.chars[c]["attacks"] and c not in ids]
        joiners = [c for c in self.here(True) if self.chars[c]["attitude"] <= -30 and self.chars[c]["attacks"] and c not in allies]
        ids = list(dict.fromkeys(list(ids) + joiners))
        for cid in ids:
            self.chars[cid]["attitude"] = min(self.chars[cid]["attitude"], -60)
            if (by or ids[0]) == "player" and not self.chars[cid].get("summon"):
                self.ripple(cid, -40, "attacked")
            self.add_memory(cid, "characters", "player", f"I fought {self.player['name']} at {self.loc()['name']}.")
        for w in self.here(True):
            if w not in ids:
                self.add_memory(w, "locations", self.loc_id(), f"{self.player['name']} fought {', '.join(self.chars[i]['name'] for i in ids)} here.")
        init, shown = {}, {}
        for cid in ["player"] + allies + ids:
            nat, txt = d20()
            dm = mod(self.chars[cid]["abilities"]["dex"])
            init[cid], shown[cid] = nat + dm, f"{txt}{dm:+d}"
        order = sorted(init, key=lambda c: (-init[c], c != "player"))
        self.talking, self.focus = None, ids[0]
        self.combat = {"order": order, "i": -1, "round": 1, "turn": None, "move": 0, "disengaged": False, "dodging": False,
                       "dist": {c: dist or self.chars[c].get("start_distance") or self.feet_between("player", c) for c in ids}, "death": [0, 0],
                       "allies": allies, "engaged": {}, "by": by or ids[0], "loc": self.loc_id(), "killed": []}
        self.say("Roll initiative! " + ", ".join(f"{self.chars[c]['name'] if c != 'player' else 'You'} {shown[c]}={init[c]}"
                                                 + (" (ally)" if c in allies else "") for c in order), "combat")
        self.next_turn()

    def next_turn(self):
        while self.combat:
            if not self.foes():
                self.say("The fight is over. You are victorious.", "good")
                self.end_combat("won")
                return
            cb = self.combat
            cb["i"] += 1
            if cb["i"] >= len(cb["order"]):
                cb["i"], cb["round"] = 0, cb["round"] + 1
            cid = cb["order"][cb["i"]]
            cb["turn"] = cid
            if cid == "player":
                cb.update(move=self.player["speed"] + sum(self.buffs(self.player, "speed")), disengaged=False, dodging=False,
                          acted=False, bonus_used=False, bonus_spell=False)
                self.player_turn_start()
                if not self.foes():
                    continue
                if self.player["hp"] > 0 and self.torpor_check():
                    continue
                if self.player["hp"] <= 0:
                    self.death_save()
                    if self.state.get("dead") or self.player["hp"] <= 0:
                        continue
                foes = ", ".join(f"{self.chars[c]['name']} {cb['dist'][c]}ft" for c in self.foes())
                self.say(f"-- Your turn (round {cb['round']}). Move {cb['move']} ft. Enemies: {foes}", "combat")
                return
            if cid in self.chars and self.chars[cid]["alive"] and self.npc_turn_start(cid):
                (self.ally_turn if cid in cb.get("allies", []) else self.npc_turn)(cid)
            if self.combat:
                self.npc_turn_end(cid)
            if self.state.get("dead"):
                self.end_combat("died")
                return

    def end_combat(self, outcome):
        """The DM sums up the fight; the summary becomes the place's memory, which every NPC there is given."""
        cb, self.combat = self.combat, None
        if not cb:
            return
        name = lambda c: "you" if c == "player" else self.chars[c]["name"]
        loc = self.locs[cb.get("loc", self.loc_id())]["name"]
        who = [c for c in cb["order"] if c != "player"]
        foes = [c for c in who if c not in cb.get("allies", [])]
        lines = [f"{name(cb.get('by', 'player')).capitalize()} started the fight at {loc} - you against {', '.join(map(name, foes))}"
                 + (f", with {', '.join(name(c) for c in cb['allies'])} at your side" if cb.get("allies") else "") + "."]
        lines += [f"{name(k).capitalize()} killed {name(v)}." for v, k in cb.get("killed", [])]
        if outcome == "fled":
            left = [c for c in foes if self.chars[c]["alive"]]
            lines.append(f"You fled" + (f", leaving {', '.join(map(name, left))} standing." if left else "."))
        elif outcome == "died":
            lines.append("You fell and did not rise.")
        else:
            lines.append("You won.")
        text = " ".join(lines)
        self.say("Fight summary: " + self.cite(text), "narr")
        mem = text.replace("you against", f"{self.player['name']} against").replace("You ", f"{self.player['name']} ") \
                  .replace("you ", f"{self.player['name']} ").replace(" you.", f" {self.player['name']}.") \
                  .replace("with you", f"with {self.player['name']}").replace("your side", f"{self.player['name']}'s side")
        write_place_memory(self.dir, cb.get("loc", self.loc_id()), f"[{self.clock_str()}] {mem}")

    def end_player_turn(self):
        if self.combat:
            self.next_turn()

    def npc_turn(self, cid):
        c, cb = self.chars[cid], self.combat
        if not c["attacks"]:
            self.say(f"{c['name']} cowers.", "combat")
            return
        d, cs = cb["dist"][cid], self.conds(c)
        speed = 0 if cs & {"restrained", "frightened"} else c["speed"] // (2 if "slowed" in cs else 1)
        swings = 1 if "slowed" in cs else c.get("multiattack", 1)
        melee = [a for a in c["attacks"] if a.get("range", 5) <= 5]
        ranged = [a for a in c["attacks"] if a.get("range", 5) > 5]
        if ranged and d > 5 and d <= ranged[0].get("long", ranged[0]["range"] * 4):
            self.npc_attack(cid, ranged[0])
        elif melee:
            if d > 5 and speed:
                step = min(speed, d - 5)
                cb["dist"][cid] = d - step
                self.say(f"{c['name']} moves {step} ft toward you.", "combat")
            if cb["dist"][cid] <= 5:
                for _ in range(swings):
                    self.npc_attack(cid, melee[0])
            elif not speed:
                self.say(f"{c['name']} can't come closer.", "combat")
        else:
            cb["dist"][cid] = max(5, d - speed)
            self.say(f"{c['name']} closes in.", "combat")

    def ally_turn(self, cid):
        """A follower fights for you: same d20 rolls against the foe's AC (or the foe's saving throw)."""
        c, cb = self.chars[cid], self.combat
        foe = cb["engaged"].get(cid)
        if foe not in self.foes():
            foe = self.focus if self.focus in self.foes() else self.foes()[0]
        d = cb["dist"][foe]
        ranged = [a for a in c["attacks"] if a.get("range", 5) > 5 and d <= a.get("long", a["range"])]
        melee = [a for a in c["attacks"] if a.get("range", 5) <= 5]
        if cb["engaged"].get(cid) == foe and melee:
            atk = melee[0]
        elif ranged and (d > 5 or not melee):
            atk = ranged[0]
        elif melee:
            cb["engaged"][cid] = foe  # shortcut: allies don't track their own distance; closing in takes one turn
            self.say(f"{c['name']} charges at {self.chars[foe]['name']}!", "combat")
            return
        else:
            self.say(f"{c['name']} can't reach anyone.", "combat")
            return
        t = self.chars[foe]
        if "save" in atk:
            nat, txt = d20()
            sv = nat + mod(t["abilities"][atk["save"]])
            if sv >= atk["dc"]:
                self.say(f"{c['name']} {atk['name']}: {t['name']} {atk['save'].upper()} save {txt}={sv} vs DC {atk['dc']} - saved.", "combat")
                return
            dmg, dtxt = roll(atk["damage"])
            self.say(f"{c['name']} {atk['name']}: {t['name']} {atk['save'].upper()} save {txt}={sv} vs DC {atk['dc']} - failed! {dmg} ({dtxt})", "good")
        else:
            nat, txt = d20()
            total = nat + atk["to_hit"]
            if not (nat == 20 or (nat != 1 and total >= t["ac"])):
                self.say(f"{c['name']} {atk['name']}: {txt}{atk['to_hit']:+d}={total} vs AC {t['ac']} - miss.", "combat")
                return
            dmg, dtxt = roll(double_dice(atk["damage"]) if nat == 20 else atk["damage"])
            self.say(f"{c['name']} {atk['name']}: {txt}{atk['to_hit']:+d}={total} vs AC {t['ac']} - "
                     f"{'CRITICAL ' if nat == 20 else ''}HIT for {max(0, dmg)} ({dtxt})", "good")
        self.hurt(foe, max(0, dmg), by=cid)

    def npc_attack(self, cid, atk):
        p = self.player
        if self.state.get("dead") or not self.combat:
            return
        if "save" in atk and p["hp"] > 0:  # e.g. Sacred Flame: you roll the saving throw
            flat, sadv = self.save_bonus(p, atk["save"])
            nat, txt = d20(sadv)
            sv = nat + mod(p["abilities"][atk["save"]]) + flat
            if sv >= atk["dc"]:
                self.say(f"{self.chars[cid]['name']} {atk['name']}: your {atk['save'].upper()} save {txt}={sv} vs DC {atk['dc']} - saved.", "combat")
                return
            dmg, dtxt = roll(atk["damage"])
            self.say(f"{self.chars[cid]['name']} {atk['name']}: your {atk['save'].upper()} save {txt}={sv} vs DC {atk['dc']} - "
                     f"failed! {dmg} damage ({dtxt})", "err")
            self.damage_player(dmg, cid, weapon=False, dtype=self.attack_type(atk))
            return
        atk = {"to_hit": atk.get("dc", 10) - 8, **atk}  # a save attack against a downed player: rolls to hit instead
        adv = self.npc_adv(cid)
        if atk.get("range", 5) > 5 and self.has_mod(p, "ranged_advantage"):
            adv = min(1, adv + 1)
        nat, txt = d20(adv)
        b, _ = self.roll_bonus(self.chars[cid], "attack_dice")  # bane on the attacker
        atk = {**atk, "to_hit": atk["to_hit"] + b}
        if p["hp"] <= 0:  # attacks on a downed player: hit = death save failure (crit = 2)
            if nat != 1 and nat + atk["to_hit"] >= self.ac(p):
                self.combat["death"][1] += 2 if nat == 20 else 1
                self.say(f"{self.chars[cid]['name']} strikes your body! Death save failures: {self.combat['death'][1]}/3", "err")
                if self.combat["death"][1] >= 3:
                    self.die()
            return
        total = nat + atk["to_hit"]
        if (nat == 20 or (nat != 1 and total >= self.ac(p))) and not (nat != 20 and self.shield_reaction(total)):
            crit = nat == 20 and not self.has_mod(p, "no_crit")
            dmg, dtxt = roll(double_dice(atk["damage"]) if crit else atk["damage"])
            dmg = max(0, dmg)
            self.say(f"{self.chars[cid]['name']} {atk['name']}: {txt}{atk['to_hit']:+d}={total} vs AC {self.ac(p)} - "
                     f"{'CRITICAL ' if crit else ''}HIT for {dmg} ({dtxt})", "err")
            self.damage_player(dmg, cid, dtype=self.attack_type(atk), ranged=atk.get("range", 5) > 5)
        elif nat == 20 or (nat != 1 and total >= self.ac(p)):
            self.say(f"{self.chars[cid]['name']}'s {atk['name']} glances off your shield of force.", "combat")
        else:
            self.say(f"{self.chars[cid]['name']} {atk['name']}: {txt}{atk['to_hit']:+d}={total} vs AC {self.ac(p)} - miss.", "combat")

    def death_save(self):
        if self.has_mod(self.player, "stabilize"):
            self.player["hp"] = 1
            self.say("Your periapt flares: the wounds close and you come to with 1 HP.", "good")
            return
        nat = random.randint(1, 20) + self.save_bonus(self.player)[0]
        ds = self.combat["death"]
        if nat == 20:
            self.player["hp"] = 1
            self.say("Death save: natural 20! You surge back to consciousness with 1 HP.", "good")
            return
        if nat == 1:
            ds[1] += 2
        elif nat >= 10:
            ds[0] += 1
        else:
            ds[1] += 1
        self.say(f"Death save: {nat}. Successes {ds[0]}/3, failures {ds[1]}/3.", "err")
        if ds[1] >= 3:
            self.die()
        elif ds[0] >= 3:
            self.player["hp"] = 1  # shortcut: 5e leaves you stable at 0 for 1d4 hours; we wake you at 1 HP so solo play continues
            self.say("You stabilize and come to with 1 HP.", "good")

    def die(self):
        self.state["dead"] = True
        self.say("*** YOU HAVE DIED ***  Your story ends here. Start a new game to try again.", "err")
        self.end_combat("died")

    def player_attack(self):
        p = self.player
        st, dx = mod(p["abilities"]["str"]), mod(p["abilities"]["dex"])
        wid = p["equipped"]["main_hand"]
        claws = self.has_mod(p, "unarmed")
        if not wid or self.items.get(wid, {}).get("type") != "weapon":
            if claws:
                return {"name": "Demon claws", "to_hit": st + p["proficiency"] + 1, "damage": f"{claws[0]}{st + 1:+d}", "range": 5, "long": 5,
                        "ranged": False, "crit_dice": ""}
            return {"name": "Unarmed strike", "to_hit": st + p["proficiency"], "damage": f"1{st:+d}", "range": 5, "long": 5, "ranged": False,
                    "crit_dice": ""}
        it = self.items[wid]
        props = it.get("props", [])
        m = dx if "ranged" in props or ("finesse" in props and dx > st) else st
        die = it["versatile"] if "versatile" in props and not p["equipped"]["off_hand"] else it["damage"]
        prof = p["proficiency"] if it.get("category") in p["weapon_prof"] else 0
        wm = self.weapon_mods(p)
        bonus = sum(x.get("damage", 0) for x in wm) + (sum(self.has_mod(p, "ranged_damage")) if "ranged" in props else 0)
        extra = "".join(f"+{x['weapon_dice']}" for x in wm if x.get("weapon_dice"))
        return {"name": it["name"], "to_hit": m + prof + sum(x.get("to_hit", 0) for x in wm), "damage": f"{die}{m + bonus:+d}{extra}",
                "range": it.get("range", 5), "long": it.get("long", it.get("range", 5)), "ranged": "ranged" in props,
                "crit_dice": "".join(f"+{x['crit_dice']}" for x in wm if x.get("crit_dice"))}

    def cmd_focus(self, arg=""):
        """Show another character in the portrait pane: /focus <name>, or no name to cycle through opponents."""
        if arg:
            cid, _ = self.match_char(arg, self.here())
            if not cid:
                self.say("No one by that name here.", "err")
                return
        else:
            foes = self.foes() or self.here(True)
            if not foes:
                self.say("No one here to focus on.", "err")
                return
            cid = foes[(foes.index(self.focus) + 1) % len(foes)] if self.focus in foes else foes[0]
        self.focus = cid
        c = self.chars[cid]
        extra = f" - {c['hp']}/{c['max_hp']} HP, {self.combat['dist'][cid]} ft away" if self.combat and cid in self.combat["dist"] else ""
        self.say(f"Focus: {c['name']}{extra}", "sys")

    def combat_target(self, arg):
        """Find a target here; pulls non-combatants into the fight. Returns cid or None (and may start combat)."""
        if not arg.strip() and self.combat and self.focus in self.foes():
            arg = self.focus  # /attack with no name hits the focused opponent
        cid, _ = self.match_char(arg, self.here(True))
        if not cid:
            self.say("Attack whom? " + ", ".join(self.chars[c]["name"] for c in self.here(True)), "err")
            return None
        self.focus = cid  # portrait shows who you're fighting
        if not self.combat:
            self.start_combat([cid], by="player")
            if self.combat and self.combat["turn"] == "player":
                return cid
            return None  # initiative: wait for your turn
        if self.combat["turn"] != "player":
            self.say("It's not your turn.", "err")
            return None
        if cid not in self.combat["order"]:
            self.combat["order"].append(cid)
            self.combat["dist"][cid] = 10
            self.chars[cid]["attitude"] = -60
            self.say(f"{self.chars[cid]['name']} joins the fight!", "combat")
        return cid

    def cmd_attack(self, arg):
        cid = self.combat_target(arg)
        if not cid:
            return
        a = self.player_attack()
        d = self.combat["dist"][cid]
        if d > a["long"]:
            self.say(f"{self.chars[cid]['name']} is {d} ft away - out of range ({a['range']} ft). /approach first.", "err")
            return
        p = self.player
        swings = self.swings() + len(self.buffs(p, "haste")) + sum(self.buffs(p, "extra_attack"))
        for _ in range(swings):
            if not self.combat or not self.chars[cid]["alive"]:
                break
            adv = self.attack_adv(cid, not a["ranged"])
            if a["ranged"] and (d > a["range"] or any(self.combat["dist"][f] <= 5 for f in self.foes())):
                adv -= 1
            self.resolve_attack(cid, a["name"], a["to_hit"], a["damage"], max(-1, min(1, adv)), a["crit_dice"])
        self.after_attack()
        self.end_player_turn()

    def resolve_attack(self, cid, name, to_hit, damage, adv=0, crit_dice=""):
        t = self.chars[cid]
        nat, txt = d20(adv)
        b, btxt = self.roll_bonus(self.player, "attack_dice")
        total, ac = nat + to_hit + b, self.ac_mods(t, t["ac"], False)
        if nat == 20 or (nat != 1 and total >= ac):
            crit = nat == 20 or bool(self.conds(t) & {"paralyzed", "unconscious"} and self.combat and self.combat["dist"].get(cid, 99) <= 5)
            damage += self.extra_damage(cid)
            dmg, dtxt = roll(double_dice(damage) + crit_dice if crit else damage)
            self.say(f"Your {name}: {txt}{to_hit:+d}{btxt}={total} vs AC {ac} - {'CRITICAL ' if crit else ''}HIT for {max(0, dmg)} ({dtxt})", "good")
            self.hurt(cid, max(0, dmg))
        else:
            self.say(f"Your {name}: {txt}{to_hit:+d}{btxt}={total} vs AC {ac} - miss.", "combat")

    def hurt(self, cid, dmg, by="player"):
        t = self.chars[cid]
        t["hp"] = max(0, t["hp"] - dmg)
        if dmg > 0 and t["hp"] > 0:
            for e in [e for e in t.get("effects", []) if e.get("condition") == "unconscious"]:
                self.end_effect(cid, e, "ends - the pain wakes them")
        if t["hp"] == 0:
            t["alive"], t["died_at"], t["effects"] = False, self.state.get("clock", 0), []
            if self.combat:
                self.combat.setdefault("killed", []).append((cid, by))
            self.say(f"{t['name']} falls!", "good")
            self.check_goal("kill", None, cid)
            if by == "player" and any(u.get("done") and u.get("sacrifice") for u in self.locs[t["location"]].get("uses", {}).values()):
                self.check_goal("sacrifice", None, t["location"])  # a life taken where a rite was begun
            if not t.get("summon") and not t.get("following") and (by == "player" or by in (self.combat or {}).get("allies", [])):
                self.gain_xp(kill_xp(t), f" for defeating {t['name']}")
            if self.talking == cid:
                self.talking = None
            if by == "player" and not t.get("summon"):
                self.ripple(cid, -100, "killed")
            killer = self.player["name"] if by == "player" else self.chars[by]["name"]
            for w in self.here(True):
                self.add_memory(w, "characters", "player", f"I saw {killer} kill {t['name']} at {self.loc()['name']}.")
            self.add_memory("player", "characters", cid, f"{'I' if by == 'player' else killer} killed {t['name']} at {self.loc()['name']}.")
            if t["inventory"]:
                self.say(f"(/loot {t['name'].split()[0].lower()} to search the body)", "dim")

    def my_turn(self):
        if not self.combat:
            self.say("You're not in combat.", "err")
            return False
        if self.combat["turn"] != "player":
            self.say("It's not your turn.", "err")
            return False
        return True

    def cmd_approach(self, arg):
        if not self.my_turn():
            return
        words = arg.split()
        feet = int(words.pop()) if words and words[-1].isdigit() else None
        cid, _ = self.match_char(" ".join(words), self.foes())
        if not cid:
            self.say("Approach whom?", "err")
            return
        cb = self.combat
        step = min(cb["move"], cb["dist"][cid] - 5, feet if feet is not None else 999)
        if step <= 0:
            self.say("You can't move closer." if cb["dist"][cid] > 5 else "You're already next to them.", "err")
            return
        cb["dist"][cid] -= step  # shortcut: 1-D distances; moving toward one foe doesn't change others
        self.player["pos"] = self.step_toward(self.pos("player"), self.pos(cid), step)
        cb["move"] -= step
        self.say(f"You move {step} ft toward {self.chars[cid]['name']} (now {cb['dist'][cid]} ft). {cb['move']} ft left.", "combat")

    def cmd_retreat(self, arg):
        if not self.my_turn():
            return
        cb = self.combat
        step = min(cb["move"], int(arg) if arg.isdigit() else cb["move"])
        if step <= 0:
            self.say("No movement left.", "err")
            return
        if not cb["disengaged"]:
            for cid in self.foes():
                if cb["dist"][cid] <= 5:
                    self.say(f"{self.chars[cid]['name']} gets an opportunity attack!", "combat")
                    self.npc_attack(cid, self.chars[cid]["attacks"][0])
        if not self.combat or self.player["hp"] <= 0:
            if self.combat:
                self.end_player_turn()
            return
        for cid in self.foes():
            cb["dist"][cid] += step
        near = min(self.foes(), key=lambda c: cb["dist"][c], default=None)
        if near:  # back away from the closest foe
            self.player["pos"] = self.step_toward(self.pos("player"), self.pos(near), -step)
        cb["move"] -= step
        self.say(f"You fall back {step} ft. {cb['move']} ft left.", "combat")

    def cmd_dash(self, arg=""):
        if self.my_turn():
            if self.combat.get("acted"):
                self.say("You've already used your action.", "err")
                return
            self.combat["move"] += self.player["speed"]
            self.combat["acted"] = True
            self.say(f"You dash. {self.combat['move']} ft of movement left.", "combat")

    def cmd_disengage(self, arg=""):
        if self.my_turn():
            if self.combat.get("acted"):
                self.say("You've already used your action.", "err")
                return
            self.combat["disengaged"] = self.combat["acted"] = True
            self.say("You disengage - you can move away without opportunity attacks.", "combat")

    def cmd_dodge(self, arg=""):
        if self.my_turn():
            self.say("You take the Dodge action.", "combat")
            self.combat["dodging"] = True  # applies to enemy attacks until your next turn (reset when it starts)
            self.end_player_turn()

    def cmd_end(self, arg=""):
        if self.my_turn():
            self.end_player_turn()


ALIASES = {"l": "look", "quest": "quests", "q": "quests", "move": "go", "walk": "go", "travel": "go", "i": "inventory", "inv": "inventory", "get": "take",
           "drink": "use", "a": "attack", "status": "sheet", "character": "sheet", "goodbye": "bye", "leave": "bye"}
COMBAT_OK = {"attack", "cast", "spells", "use", "approach", "retreat", "dash", "disengage", "dodge", "end", "go", "flee", "look", "inventory",
             "roll", "help", "mission", "sheet", "equip", "unequip", "who", "map", "save", "explain", "read", "quests", "focus"}
