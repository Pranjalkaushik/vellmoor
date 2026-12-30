import json
"""Self-checks: python3 test_game.py"""
import random
import re
import tempfile
from pathlib import Path

import engine
from dice import double_dice, roll

# every test save goes under one folder that is removed at exit (they used to pile up in /tmp)
import atexit
import shutil
tempfile.tempdir = tempfile.mkdtemp(prefix="vellmoor-tests-")
atexit.register(shutil.rmtree, tempfile.tempdir, True)


TAG = re.compile(r"\[(\w+)(?::\s*([^\]]*))?\]")


def as_struct(raw, schema):
    """Test scripts write replies in the compact tag style; turn them into the structured dict the game receives from LangChain."""
    tags = {k.lower(): (v or "").strip() for k, v in TAG.findall(raw)}
    text = TAG.sub("", raw).strip()

    def quest(spec):
        p = [x.strip() for x in spec.split("|")] + ["", "", "", ""]
        return {"title": p[0], "ask": p[1], "needs": [n for n in p[2].split(";") if n.strip()], "rewards": [r for r in p[3].split(",") if r.strip()]}
    if schema == "quest_check":
        return {"quest": quest(tags["quest"]) if "quest" in tags else None}
    if schema == "narration":
        return {"text": text}
    if schema == "overheard":
        return {"lines": [{"speaker": a.strip(), "words": b.strip()} for a, b in (l.split(":", 1) for l in text.splitlines() if ":" in l)],
                "summary": tags.get("summary", "")}
    narr = re.search(r"^NARRATION:\s*(.+)$", text, re.M)
    if narr:
        text = (text[:narr.start()] + text[narr.end():]).strip()
    m = re.fullmatch(r"(.+?)\s*x(\d+)", tags.get("give", ""))
    order = lambda v: dict(zip(("who", "to"), v.split(":", 1))) if v else None
    return {"narration": narr.group(1) if narr else "", "speech": text, "attitude": int(tags.get("attitude") or 0),
            "remember": tags.get("remember", ""), "take": tags.get("take"), "go": tags.get("go"), "ask": tags.get("ask"),
            "give": [{"item": m.group(1), "qty": int(m.group(2))} if m else {"item": tags["give"], "qty": 1}] if tags.get("give") else [],
            "follow": "follow" in tags, "stay": "stay" in tags, "attack": "attack" in tags, "refuse": "refuse" in tags,
            "block": "block" in tags, "unblock": "unblock" in tags,
            "quest": quest(tags["quest"]) if "quest" in tags else None, "send": order(tags.get("send")), "fetch": order(tags.get("fetch"))}


class Structured:
    def structured(self, system, messages, schema, max_tokens=700, fast=False):
        return as_struct(self.chat(system, messages, max_tokens, fast), schema)


def set_gold(ch, n):
    ch["inventory"] = [e for e in ch["inventory"] if e["id"] != "gold"] + ([{"id": "gold", "qty": n}] if n else [])


class FakeLLM(Structured):
    def chat(self, system, messages, max_tokens=500, fast=False):
        if "ASCII" in system:
            return "```\n /\\_/\\\n( o.o ) Kitty\n```\n```\n ywwwy\nyywwwyy\n```"
        return "*nods* Aye.\n[attitude:50]\n[remember:They were polite.]\n[give:rations]"


def new_game(scenario_id, cls="fighter", llm=None):
    d = tempfile.mkdtemp()
    engine.build_world(d)
    engine.write_json(Path(d) / "characters/player/character.json",
                      engine.create_player("Tess", "human", cls, [15, 14, 13, 12, 10, 8]))
    g = engine.Game(d, llm)
    g.start(g.seed["scenarios"][scenario_id])
    return g, d


def texts(out):
    return " | ".join(t for t, _ in out)


def test_dice():
    import dice
    n = dice.COUNT
    t, txt = roll("1d20+3")
    nat, ntxt = dice.d20()
    assert dice.COUNT == n + 2 and dice.ROLLS[-2:] == [("1d20+3", t, txt), ("d20", nat, ntxt)]  # the Dice box shows these
    frames = engine.HERE / "assets" / "dice" / "frames"
    assert all((frames / f"r{r:02d}_f{f:02d}.png").exists() for r in range(20) for f in range(12))
    rng = random.Random(1)
    for _ in range(200):
        t, _ = roll("2d6+3", rng)
        assert 5 <= t <= 15
        t, _ = roll("4d6kh3", rng)
        assert 3 <= t <= 18
    assert roll("1d1-1")[0] == 0
    assert double_dice("2d4+2") == "4d4+2"
    for bad in ("", "d", "2d6 3", "abc", "1d20+"):
        try:
            roll(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_world_and_reset():
    g, d = new_game("tithe")
    assert (Path(d) / "world.json").exists()
    assert (Path(d) / "characters/pell/memory/locations/tithe_crypt/seed_0001.md").exists()
    assert (Path(d) / "characters/sister_maren/memory/characters/player").exists()
    g.handle("/go tavern")
    g.handle("/talk brannoc hello")
    assert list((Path(d) / "characters/brannoc/memory/characters/player").glob("play_*.md"))
    engine.build_world(d)  # new game: play memories gone, seed memories back
    assert not list((Path(d) / "characters/brannoc/memory/characters/player").glob("*.md"))
    assert (Path(d) / "characters/brannoc/memory/characters/pell/seed_0001.md").exists()


def test_refuses_foreign_folder():
    d = tempfile.mkdtemp()
    (Path(d) / "characters").mkdir()
    assert engine.check_new_game_dir(d)
    try:
        engine.build_world(d)
        raise AssertionError("should refuse")
    except ValueError:
        pass
    assert (Path(d) / "characters").exists()


def test_world_tracking_read_and_movement():
    g, d = new_game("death_house")
    start = engine.read_json(Path(d) / "world_start.json")
    assert "player" in start["locations"]["barovia_village"]["characters"]
    assert "hidden:dh_secret_room" in start["objects"]["strahd_letter"]["at"]
    assert "greymist_road" in start["connections"]["barovia_village"]
    # /read
    g.add_item(g.player, "strahd_letter")
    assert "worms writhing" in texts(g.handle("/read letter"))
    assert "nothing to read" in texts(g.handle("/read rations"))
    # moving updates the live world; the start snapshot never changes
    g.handle("/go mists")
    g.handle("/go harrowgate")
    g.handle("/drop letter")
    w = engine.read_json(Path(d) / "world.json")
    assert "player" in w["locations"]["harrowgate_square"]["characters"]
    assert "player" not in w["locations"]["barovia_village"]["characters"]
    assert "location:harrowgate_square" in w["objects"]["strahd_letter"]["at"]
    assert "strahd_letter" in w["locations"]["harrowgate_square"]["objects"]
    assert engine.read_json(Path(d) / "world_start.json") == start
    # no skipping: square -> sunken shrine isn't a connection
    try:
        g.move("player", "sunken_shrine")
        raise AssertionError("teleport allowed")
    except ValueError:
        pass
    # an edited character.json is put back where world.json says
    p = engine.read_json(Path(d) / "characters/player/character.json")
    p["location"] = "sunken_shrine"
    engine.write_json(Path(d) / "characters/player/character.json", p)
    g2 = engine.Game(d)
    assert g2.player["location"] == "harrowgate_square"
    assert "world check" in texts(g2.handle("/look"))


class ScriptLLM(Structured):
    """Replies with whatever tags the test queues."""
    def __init__(self):
        self.reply = ""

    def chat(self, system, messages, max_tokens=500, fast=False):
        return self.reply


def test_npcs_move():
    llm = ScriptLLM()
    g, d = new_game("tithe", llm=llm)
    g.player["location"] = "rusty_lantern"
    pell = g.chars["pell"]
    # relationship too low (Pell: trust 3 -> 38, + criminal 15 = 53): no roll at all
    engine.d20 = lambda adv=0: (20, "d20[20]")
    pell["attitude"] = 0
    llm.reply = "Maybe.\n[go:temple_of_dawn]"
    out = texts(g.handle("/talk pell come to the temple"))
    assert "needs relationship +53" in out and "Persuasion check" not in out and pell["location"] == "rusty_lantern"
    # relationship ok but the roll fails: no travel, and no retry for an hour
    pell["attitude"] = 60
    engine.d20 = lambda adv=0: (1, "d20[1]")
    assert "isn't convinced" in texts(g.handle("/say please go"))
    assert "already refused" in texts(g.handle("/say please go"))
    assert pell["location"] == "rusty_lantern" and not pell.get("travel")
    pell.pop("locked")
    engine.d20 = lambda adv=0: (20, "d20[20]")
    # trusted + persuaded: walks there stop by stop (tavern -> square -> temple), taking his things and a picked-up object
    pell["attitude"] = 60
    g.locs["rusty_lantern"]["items"].append({"id": "pells_dagger", "qty": 1})
    llm.reply = "Fine.\n[take:pells_dagger]\n[go:temple_of_dawn]"
    out = texts(g.handle("/say meet Maren at the temple"))
    assert "picks up" in out and "sets off" in out and pell["travel"]["route"] == ["harrowgate_square", "temple_of_dawn"]
    assert "pell" not in g.here()
    w = engine.read_json(Path(d) / "world.json")
    assert "pell" in w["on_the_road"] and "pell" not in w["locations"]["rusty_lantern"]["characters"]
    g.handle("/rest")  # 8 hours pass
    assert pell["location"] == "temple_of_dawn" and "travel" not in pell
    w = engine.read_json(Path(d) / "world.json")
    assert "pell" in w["locations"]["temple_of_dawn"]["characters"]
    assert "character:pell" in w["objects"]["pells_dagger"]["at"]
    # follow: comes along on each step the player takes
    g.player["location"] = "temple_of_dawn"
    llm.reply = "Lead on.\n[follow]"
    g.handle("/talk pell follow me")
    assert "follows you" in texts(g.handle("/go square")) and pell["location"] == "harrowgate_square"
    # bound / guarding characters never leave
    g.player["location"] = "dh_childrens_room"
    g.chars["rose_ghost"]["attitude"] = 90
    llm.reply = "Yes!\n[follow]"
    assert "cannot leave" in texts(g.handle("/talk rose come with me"))
    # fixed schedule: Varn goes to the temple at noon, back at 13:00
    varn = g.chars["captain_varn"]
    g.state["clock"] = g.state["npc_clock"] = 11 * 60 + 50
    g.player["location"] = "harrowgate_square"
    g.handle("/look")
    g.state["clock"] = 12 * 60
    g.handle("/look")
    assert varn.get("travel")  # on the road, not teleported
    g.state["clock"] = 12 * 60 + 30
    g.handle("/look")
    assert varn["location"] == "temple_of_dawn"
    g.state["clock"] = 13 * 60 + 10
    g.handle("/look")
    assert varn["location"] == "harrowgate_square"


def test_npc_types_change_persuasion():
    g, _ = new_game("tithe")
    need = {cid: g.persuade_need(cid) for cid in ("thorn_illusion", "oswin", "captain_varn", "giant_frog")}
    assert need["thorn_illusion"] == 22 and need["oswin"] == 27  # child +0, commoner +5
    assert need["captain_varn"] == 94  # guard: 34 + 60, very hard
    assert need["giant_frog"] is None  # monsters never
    varn = g.chars["captain_varn"]
    varn["attitude"] = 90
    g.player["location"] = "harrowgate_square"
    assert not g.persuade("captain_varn", "leave her post")
    assert all("type" in c["fixed"] for cid, c in g.chars.items() if cid != "player")  # type is in every sheet


def test_combat_portrait_follows_target():
    g, _ = new_game("tithe")
    g.player["location"] = "tithe_crypt"
    g.player["hp"] = g.player["max_hp"] = 999  # dice must not knock the player out mid-test
    g.handle("/look")  # hostiles attack
    assert g.combat and g.focus in g.foes()
    while g.combat and g.combat["turn"] != "player":
        g.handle("/end")
    g.handle("/attack mortgrim")
    assert g.focus == "ghoul_mortgrim"
    g.chars["ghoul_mortgrim"]["alive"], g.chars["ghoul_mortgrim"]["hp"] = False, 0
    g.handle("/look")
    assert g.focus == "skeleton_guard"  # next opponent still standing
    g.chars["ghoul_mortgrim"]["alive"], g.chars["ghoul_mortgrim"]["hp"] = True, 5
    assert "Focus: Mortgrim the Hungry" in texts(g.handle("/focus"))  # cycles
    assert "Focus: Restless Skeleton" in texts(g.handle("/focus"))
    g.handle("/focus mortgrim")
    assert g.focus == "ghoul_mortgrim"


def test_all_classes():
    seed = engine.load_seed()
    assert len(seed["classes"]) == 12
    for cid, c in seed["classes"].items():
        g, _ = new_game("tithe", cls=cid)
        p = g.player
        assert all(e["id"] in seed["items"] for e in p["inventory"]) and all(s in seed["spells"] for s in p["spells"])
        assert all(v is None or v in [e["id"] for e in p["inventory"]] for k, v in p["equipped"].items() if k != "belt")
        assert (engine.HERE / engine.PORTRAITS["classes"][cid]).exists()
        if cid in ("barbarian", "monk"):  # unarmored defense
            un = {"barbarian": "con", "monk": "wis"}[cid]
            assert g.ac(p) == 10 + engine.mod(p["abilities"]["dex"]) + engine.mod(p["abilities"][un])
    assert new_game("tithe", cls="monk")[0].player["speed"] == 40


def test_npc_combat_uses_class_and_rolls():
    g, _ = new_game("tithe")
    varn, maren = g.chars["captain_varn"], g.chars["sister_maren"]
    # fighter L3, CON 14: 10+2 + 2*(6+2) = 28 HP; breastplate 14 + DEX 1 = AC 15; longsword STR 16 +3, proficient +2
    assert (varn["max_hp"], varn["ac"]) == (28, 15)
    assert varn["attacks"][0] == {"name": "Longsword", "to_hit": 5, "damage": "1d8+3", "range": 5, "long": 5}
    # cleric cantrip becomes a save attack: DC 8 + prof 2 + WIS 3
    flame = next(a for a in maren["attacks"] if a["name"] == "Sacred Flame")
    assert flame["save"] == "dex" and flame["dc"] == 13
    # the player rolls the save
    g.player["location"] = "temple_of_dawn"
    g.start_combat(["sister_maren"])
    g.out = []
    g.combat["dist"]["sister_maren"] = 30
    g.npc_attack("sister_maren", flame)
    assert "your DEX save d20[" in texts(g.out)
    # a follower joins on your side and rolls its own attacks
    g2, _ = new_game("tithe")
    g2.player["location"] = "tithe_crypt"
    nessa = g2.chars["nessa"]
    nessa["location"], nessa["following"] = "tithe_crypt", True
    out = texts(g2.handle("/look"))
    assert "Nessa Reed d20[" in out and "(ally)" in out
    assert "nessa" not in g2.foes()
    for _ in range(6):
        if not g2.combat:
            break
        g2.handle("/end")
    log = texts([tuple(m) for m in g2.state["log"]])
    assert re.search(r"Nessa Reed (Longbow|Shortsword): d20\[|Nessa Reed charges at", log)  # bow at range, sword in melee


def test_npc_reply_obeys_persuasion_rules():
    llm = ScriptLLM()
    g, _ = new_game("tithe", llm=llm)
    g.player["location"] = "temple_of_dawn"
    maren = g.chars["sister_maren"]
    maren["attitude"] = 41  # clergy needs 49
    seen = []
    llm.chat = lambda system, messages, max_tokens=500, fast=False: seen.append(system) or "I cannot.\n[refuse]"
    out = texts(g.handle("/talk maren come with me"))
    assert "you REFUSE" in seen[-1] and "relationship +41, you need +49" in seen[-1]
    assert "needs relationship +49" in out and "[refuse]" not in out
    # gate met + roll succeeds -> the LLM is told to agree, and the follow tag works
    maren["attitude"] = 70
    engine.d20 = lambda adv=0: (20, "d20[20]")
    llm.chat = lambda system, messages, max_tokens=500, fast=False: seen.append(system) or "Lead on.\n[follow]"
    out = texts(g.handle("/say come with me"))
    assert "you AGREE" in seen[-1] and "Persuasion check: d20[20]" in out and maren["following"]
    # already following: asking again is not a new roll (a fumble here used to make them refuse)
    engine.d20 = lambda adv=0: (1, "d20[1]")
    llm.chat = lambda system, messages, max_tokens=500, fast=False: seen.append(system) or "Aye, right behind you."
    out = texts(g.handle("/say are you coming with me?"))
    assert "Persuasion check" not in out and "you AGREE" in seen[-1] and maren["following"]
    # bound (a spirit tied to her house): no roll, and she's told she can't leave, so she doesn't promise to come
    rose = g.chars["rose_ghost"]
    g.player["location"], rose["attitude"] = rose["location"], 90
    out = texts(g.handle("/talk rose come with me to the cellar"))
    assert "Persuasion check" not in out and "you cannot leave" in seen[-1] and "cannot leave the house" in seen[-1]
    assert not rose.get("following")


def test_threats_roll_intimidation_against_npc():
    llm = ScriptLLM()
    g, _ = new_game("tithe", llm=llm)  # fighter: proficient in intimidation
    g.player["location"] = "rusty_lantern"
    brannoc = g.chars["brannoc"]
    assert all("insight" in c.get("skills", {}) for c in g.seed["characters"].values())
    seen = []
    # DC = 10 + insight 3 + (courage 6 - 5) + (power 3 - 5)//2 = 13; a threat skips the relationship gate
    brannoc["attitude"] = -50
    engine.d20 = lambda adv=0: (15, "d20[15]")
    llm.chat = lambda system, messages, max_tokens=500, fast=False: seen.append(system) or "F-fine. Take it.\n[give:rations]"
    out = texts(g.handle("/talk brannoc give me your rations or else"))
    assert "Intimidation check: d20[15]" in out and "vs DC 13 - success" in out and "Brannoc Teel is cowed" in out
    assert "THREATENING you. You are frightened" in seen[-1] and any(e["id"] == "rations" for e in g.player["inventory"])
    assert brannoc["attitude"] == -55 and out.count("Intimidation check") == 1
    # a failed threat: refuses, likes you less, and is locked for 1 + (missed by - 1)//4 turns (max 5)
    engine.d20 = lambda adv=0: (1, "d20[1]")
    llm.chat = lambda system, messages, max_tokens=500, fast=False: seen.append(system) or "Get out.\n[refuse]"
    out = texts(g.handle("/say I'll kill you"))
    assert "- fail" in out and "is not afraid" in out and "it fails" in seen[-1] and brannoc["attitude"] == -65
    bonus = engine.mod(g.player["abilities"]["cha"]) + g.player["proficiency"]
    n = min(5, 1 + (13 - (1 + bonus) - 1) // 4)
    assert f"again for {n} turn(s)" in out
    for left in range(n, 0, -1):
        assert f"called your bluff; try again in {left} turn(s)" in texts(g.handle("/say last chance"))
    assert "Intimidation check" in texts(g.handle("/say last chance"))  # lock over: a new roll
    # fearless (courage 10) can't be intimidated; plain talk rolls nothing; a request shows the persuasion roll at once
    g.seed["characters"]["brannoc"]["fixed"]["values"]["courage"] = 10
    brannoc.pop("locked", None)
    assert "fearless" in texts(g.handle("/say do it or else"))
    llm.chat = lambda system, messages, max_tokens=500, fast=False: "Aye."
    assert "check" not in texts(g.handle("/say nice weather"))
    brannoc["attitude"] = 90
    engine.d20 = lambda adv=0: (20, "d20[20]")
    assert "Persuasion check: d20[20]" in texts(g.handle("/say please come with me"))


def test_give_gets_narration_and_reaction():
    llm = ScriptLLM()
    g, _ = new_game("tithe", llm=llm)
    g.player["location"] = "rusty_lantern"
    g.add_item(g.player, "rations", 2)
    llm.reply = "NARRATION: Brannoc weighs the rations in one big hand and grins.\n*nods* Kind of you, friend.\n[attitude:2]"
    out = g.handle("/give rations to brannoc")
    assert ("Brannoc weighs the rations in one big hand and grins.", "react") in out  # DM box
    assert any(st.startswith("npc:") and "Kind of you" in t for t, st in out)  # dialogue box
    assert not any("NARRATION" in t for t, _ in out)
    llm.reply = "NARRATION: Pell pockets it without a word."  # reacts silently: no dialogue line
    out = g.handle("/give rations to pell")
    assert ("Pell pockets it without a word.", "react") in out and not any(st.startswith("npc:") for _, st in out)
    g2, _ = new_game("tithe")  # offline: fixed narration
    g2.player["location"] = "rusty_lantern"
    assert ("Brannoc Teel takes the Potion of Healing.", "react") in g2.handle("/give potion to brannoc")


def test_npc_orders_send_and_fetch():
    llm = ScriptLLM()
    g, _ = new_game("tithe", llm=llm)
    g.player["location"] = "rusty_lantern"
    pell, varn = g.chars["pell"], g.chars["captain_varn"]
    assert g.obeys("brannoc", "pell") == (g.seed["characters"]["brannoc"]["fixed"]["values"].get("power", 0)
                                          >= g.seed["characters"]["pell"]["fixed"]["values"].get("power", 10)
                                          or g.seed["characters"]["pell"]["fixed"]["values"].get("loyalty", 0) >= 6)
    g.obeys = lambda boss, cid: cid == "pell"  # rule tested above; force it here to test the tags
    llm.reply = f"Pell, fetch the Captain.\n[fetch:pell:captain_varn]"
    g.handle("/talk brannoc where is the captain?")
    assert pell.get("travel") and pell["travel"]["fetch"]["who"] == "captain_varn"
    g.state["clock"] += 600  # long enough for both legs
    g.handle("/look")
    g.state["clock"] += 600
    g.handle("/look")
    assert pell["location"] == "rusty_lantern" and varn["location"] == "rusty_lantern"
    llm.reply = "Go on, Brannoc.\n[send:brannoc:harrowgate_square]"  # brannoc doesn't obey (forced rule): refused, no move
    out = texts(g.handle("/talk pell send brannoc out"))
    assert "doesn't take orders" in out and g.chars["brannoc"]["location"] == "rusty_lantern"


def test_scene_changes_are_announced():
    g, _ = new_game("tithe")
    g.player["location"] = "harrowgate_square"  # the hub: trips between outer places pass through it
    pell = g.chars["pell"]
    route = g.path(pell["location"], "temple_of_dawn")
    assert "harrowgate_square" in route[:-1], route
    g.send("pell", "temple_of_dawn", "test")
    events = []
    for _ in range(12):
        g.state["clock"] += 15
        events += [t for t, st in g.handle("/look") if st == "event"]
    assert any("Pell Quickfinger arrives from" in e and "passing through" in e for e in events), events
    assert any("Pell Quickfinger leaves toward" in e for e in events), events
    # characters at the spot remember it too (shown to them as memories of the place)
    for wid in g.here():
        mem = " ".join(g.read_memories(wid, "locations", "harrowgate_square"))
        assert "Pell Quickfinger arrived from" in mem and "Pell Quickfinger left toward" in mem, (wid, mem)
    assert g.here(), "need a witness in the square"
    g.send("pell", "rusty_lantern", "back")  # starting elsewhere: arrival at the player's spot is announced once
    events = []
    for _ in range(12):
        g.state["clock"] += 15
        events += [t for t, st in g.handle("/look") if st == "event"]
    pe = [e for e in events if e.startswith("Pell")]
    assert sum("arrives from" in e for e in pe) == 1 and sum("leaves toward" in e for e in pe) == 1, events


def test_listen_to_npc_conversations():
    llm = ScriptLLM()
    g, _ = new_game("tithe", llm=llm)
    g.player["location"] = "rusty_lantern"
    g.state["convos"] = []
    random.seed(1)
    g.update_convos = lambda: None  # no random chats for the first check
    assert "Nobody here is talking" in texts(g.handle("/listen"))
    del g.update_convos
    assert g.start_convo("brannoc", "pell", "the Captain")
    assert not g.start_convo("pell", "brannoc", "again")  # one talk per person
    assert "Brannoc Teel and Pell Quickfinger are talking to each other" in texts(g.handle("/look"))
    llm.reply = "Brannoc: *low* The Captain's late.\nPell: She's always late.\n[summary: they grumble that the Captain is late]"
    out = g.handle("/listen pell")
    assert any(st.startswith("npc:") and t.startswith("Brannoc Teel: ") for t, st in out)
    assert any(st.startswith("npc:") and t.startswith("Pell Quickfinger: ") for t, st in out)
    assert "Captain is late" in " ".join(g.read_memories("pell", "characters", "brannoc"))
    assert "Overheard" in " ".join(g.read_memories("player", "characters", "brannoc"))
    g.handle("/talk pell hello")  # the player takes Pell's attention: their talk ends
    assert not any("pell" in (x["a"], x["b"]) for x in g.convos_here())  # others may start a random chat


def test_npc_addressing_another_npc_gets_an_answer():
    llm = ScriptLLM()
    g, _ = new_game("tithe", llm=llm)
    g.player["location"] = "rusty_lantern"
    g.chars["captain_varn"]["location"] = "rusty_lantern"
    g.sync_world()
    calls = []
    replies = iter(["Teel. Did you say it? Yes or no.\n[ask:brannoc]",
                    "NARRATION: Brannoc sets down the mug.\nNo, Captain. The druid's twisting it.\n[ask:captain_varn]"])
    llm.chat = lambda system, messages, max_tokens=500, fast=False: calls.append(system) or next(replies)
    out = g.handle("/talk varn ask the man")
    assert any(t.startswith("Captain Ilsa Varn: Teel.") for t, _ in out)
    assert ("Brannoc sets down the mug.", "react") in out
    assert any(st.startswith("npc:") and t.startswith("Brannoc Teel: No, Captain.") for t, st in out)
    assert len(calls) == 2  # Brannoc's own [ask] doesn't bounce back
    assert "Captain Ilsa Varn said to me" in " ".join(g.read_memories("brannoc", "characters", "captain_varn"))
    # that exchange is now a tracked talk between the two: /listen continues it, and they know the player is there
    cv = g.convos_here()
    assert cv and {cv[0]["a"], cv[0]["b"]} == {"captain_varn", "brannoc"} and len(cv[0]["said"]) == 2
    llm.chat = lambda system, messages, max_tokens=500, fast=False: calls.append(system) or "Varn: Fine.\nBrannoc: Fine.\n[summary: x]"
    out = g.handle("/listen varn")
    assert "standing right there" in calls[-1] and "Teel. Did you say it?" in calls[-1]
    assert any(t.startswith("Brannoc Teel: Fine.") for t, _ in out)


def test_quest_detected_without_tag_and_names_resolve():
    llm = ScriptLLM()
    g, _ = new_game("death_house", llm=llm)
    g.player["location"] = "temple_of_dawn"
    replies = iter(["Go to the Rusty Lantern and find Brannoc, who holds the sealed coffer.\n[attitude:1]",
                    "[quest:The Sealed Coffer | Find Brannoc at the tavern. | visit The Rusty Lantern; talk Brannoc Teel | 10 gold]"])
    llm.chat = lambda system, messages, max_tokens=500, fast=False: next(replies)
    out = texts(g.handle("/talk maren what must I do?"))
    q = g.state["quests"][-1]
    assert "New quest: The Sealed Coffer" in out and q["giver"] == "sister_maren"
    assert q["needs"][0]["where"] == "rusty_lantern" and q["needs"][1]["who"] == "brannoc" and q["reward"]["gold"] == 10
    g.player["location"] = "rusty_lantern"  # small talk: no extra detection call
    calls = []
    llm.chat = lambda system, messages, max_tokens=500, fast=False: calls.append(1) or "Good morning to you."
    g.handle("/talk brannoc hello")
    assert len(calls) == 1


def test_give_gold():
    g, _ = new_game("death_house")
    g.player["location"] = "rusty_lantern"
    set_gold(g.player, 10)
    set_gold(g.chars["brannoc"], 0)
    gold = lambda: (g.gold(g.player), g.gold(g.chars["brannoc"]))
    assert "You give 4 gold to Brannoc Teel." in texts(g.handle("/give 4 Gold to Brannoc Teel"))
    assert gold() == (6, 4)
    assert "How much?" in texts(g.handle("/give gold to Brannoc"))
    assert "You have 6 gold." in texts(g.handle("/give 50 gold to brannoc"))
    g.handle("/give all gold to brannoc")
    assert gold() == (0, 10)
    # the NPC gives change back as Gold Coins - never more than they hold
    llm = ScriptLLM()
    g.llm = llm
    engine.d20 = lambda adv=0: (20, "d20[20]")
    llm.reply = "Here's your change.\n[give:GC x7]"
    out = texts(g.handle("/talk brannoc here is something"))
    assert "Brannoc Teel gives you: Gold Coin x7." in out and gold() == (7, 3)
    assert "{GC} Gold Coin x3" in g.npc_prompt("brannoc", "x")
    llm.reply = "Take it all.\n[give:gold x500]"
    g.handle("/say thanks friend")
    assert gold() == (10, 0)
    # paid goods: gold buys credit, the NPC hands over N items without a persuasion roll
    llm.reply = "NARRATION: He pockets it."
    g.handle("/give 5 gold to brannoc")
    assert "PAID you 5 gold" in g.npc_prompt("brannoc", "x")
    engine.d20 = lambda adv=0: (1, "d20[1]")  # a roll would fail - so none must happen
    llm.reply = "Five ales, friend.\n[give:ale x5]"
    out = texts(g.handle("/say five ales please"))
    assert "Brannoc Teel gives you: Mug of Ale x5." in out and "Persuasion" not in out
    assert next(e["qty"] for e in g.player["inventory"] if e["id"] == "ale") == 5 and not g.chars["brannoc"]["credit"]
    g.handle("/bye")
    assert "You drink the ale." in texts(g.handle("/use ale"))
    assert next(e["qty"] for e in g.player["inventory"] if e["id"] == "ale") == 4


def test_shops_and_npc_gifts():
    llm = ScriptLLM()
    g, _ = new_game("death_house", llm=llm)
    g.player["location"] = "rusty_lantern"
    set_gold(g.player, 10)
    out = texts(g.handle("/shop"))
    assert "Brannoc Teel sells:" in out and "Mug of Ale" in out and "1 gold" in out
    assert "YOU ARE A SHOPKEEPER" in g.npc_prompt("brannoc", "x") and "{HR5F} Hempen Rope (50 ft) 2 gold" in g.npc_prompt("brannoc", "x")
    assert "That'll be 4 gold" in texts(g.handle("/buy rope x2"))  # a quote first, from the shopkeeper
    assert "You buy Hempen Rope (50 ft) x2 from Brannoc Teel for 4 gold." in texts(g.handle("/yes"))
    assert "nothing to agree" in texts(g.handle("/yes"))
    assert g.gold(g.player) == 6 and not any(e["id"] == "rope" for e in g.chars["brannoc"]["inventory"] if e["qty"] > 0)
    assert "costs 1 gold" in texts(g.handle("/buy 9 rations"))  # 9 gold needed, 6 held
    assert "Nobody here sells that" in texts(g.handle("/buy longsword"))
    # a freely offered gift from their own pack: no roll; something they don't hold can't be handed over
    engine.d20 = lambda adv=0: (1, "d20[1]")
    llm.reply = "*slides a mug over* On the house.\n[give:ale]"
    out = texts(g.handle("/talk brannoc long day"))
    assert "Brannoc Teel gives you: Mug of Ale." in out and "Persuasion" not in out
    llm.reply = "*slides a mug over* On the house.\n[give:mug of stout]"
    out = texts(g.handle("/say another"))
    assert "has no mug of stout to give" in out and not any(e["id"].startswith("custom_") for e in g.player["inventory"])
    # asking for something unpaid needs persuasion (the roll fails here); quest objects can't be conjured
    llm.reply = "Fine, take it.\n[give:club]"
    out = texts(g.handle("/say give me your club"))
    assert ("Persuasion check" in out or "won't be persuaded" in out) and not any(e["id"] == "club" for e in g.player["inventory"])
    llm.reply = "Here.\n[give:heart_locket]"
    g.handle("/say nice night")
    assert not any(e["id"] == "heart_locket" for e in g.player["inventory"])


def test_townsfolk_info_only():
    llm = ScriptLLM()
    g, d = new_game("tithe", llm=llm)
    g.player["location"] = "harrowgate_square"
    assert "Wick (Street Urchin) - " in texts(g.handle("/look")) and "[local - ask around]" in texts(g.handle("/look"))
    prompt = g.npc_prompt("wick", "what happened here?")
    assert "You are a LOCAL with no part in any quest" in prompt and "halfling in a big green coat" in prompt  # memory of the place
    calls = []
    llm.chat = lambda system, messages, max_tokens=500, fast=False: calls.append(1) or \
        "Go find the halfling, mister!\n[quest:Find Him | Find the halfling. | talk pell | 5 gold]"
    g.handle("/talk wick what happened here?")
    assert not g.state.get("quests") and len(calls) == 1  # no quest, and no extra detection call
    assert g.add_quest("brannoc", "Ask Wick | Ask the urchin. | talk wick") is None  # never part of a quest
    # an old save (made before townsfolk existed) gains them on load
    import shutil
    g.save()
    shutil.rmtree(Path(d) / "characters" / "wick")
    g2 = engine.Game(Path(d), None)
    assert g2.chars["wick"]["location"] == "harrowgate_square" and not g2.fixes
    assert "wick" in g2.here() if g2.loc_id() == "harrowgate_square" else True


def test_royals_live_in_the_keep_and_old_saves_follow():
    g, d = new_game("tithe")
    assert {c: g.chars[c]["location"] for c in ("aldric_pretender", "lady_corvina", "tobble")} == dict.fromkeys(
        ("aldric_pretender", "lady_corvina", "tobble"), "harrow_keep")
    g.player["location"] = "harrowgate_square"
    g.handle("/go keep")
    assert g.loc_id() == "harrow_keep" and "aldric_pretender" in g.here()
    # an old save: no keep, the king on the Greymist road under his old sheet
    g.player["location"] = "harrowgate_square"
    g.locs.pop("harrow_keep")
    g.locs["harrowgate_square"]["exits"].pop("keep")
    k = g.chars["aldric_pretender"]
    k.update(location="greymist_road", class_="x")
    k.pop("home")
    g.locs["greymist_road"]["characters"].append("aldric_pretender")
    g.save()
    g2 = engine.Game(Path(d), None)
    assert g2.chars["aldric_pretender"]["location"] == "harrow_keep" and not g2.fixes
    assert "aldric_pretender" in g2.locs["harrow_keep"]["characters"] and "aldric_pretender" not in g2.locs["greymist_road"]["characters"]
    assert g2.locs["harrowgate_square"]["exits"]["keep"]["to"] == "harrow_keep"
    g2.handle("/go keep")
    assert g2.loc_id() == "harrow_keep"


def test_guards_block_and_you_can_flee():
    llm = ScriptLLM()
    g, _ = new_game("tithe", llm=llm)
    g.player["location"] = "harrowgate_square"
    g.player["hp"] = g.player["max_hp"] = 999
    llm.reply = "Not so fast. You're coming with me.\n[block]"
    assert "steps into your path" in texts(g.handle("/talk guardsman_brisk halt?"))
    g.handle("/bye")
    out = texts(g.handle("/go tavern"))
    assert "blocks your way" in out and g.loc_id() == "harrowgate_square"
    llm.reply = "Nobody stops me.\n[block]"  # a commoner can't block
    g.handle("/talk wick hi")
    g.handle("/bye")
    assert g.blockers() == ["guardsman_brisk"]
    # fleeing: a fight starts, the guard stands right by you and gets an opportunity attack as you go
    real = engine.d20
    engine.d20 = lambda adv=0: (20, "d20[20]")  # initiative ties go to the player
    out = texts(g.handle("/flee tavern"))
    engine.d20 = real
    assert "slip past" in out and "Roll initiative" in out and "opportunity attack" in out and "You flee the fight" in out
    assert g.loc_id() == "rusty_lantern" and not g.combat and not g.chars["guardsman_brisk"].get("blocking")
    # unblock lets you go
    g.player["location"] = "harrowgate_square"
    g.chars["guardsman_brisk"]["attitude"] = 0
    g.chars["guardsman_brisk"]["blocking"] = "harrowgate_square"
    llm.reply = "Fine, off with you.\n[unblock]"
    assert "steps aside" in texts(g.handle("/talk guardsman_brisk sorry"))
    g.handle("/bye")
    g.handle("/go tavern")
    assert g.loc_id() == "rusty_lantern"


def test_quests():
    llm = ScriptLLM()
    g, d = new_game("tithe", llm=llm)
    g.player["location"] = "rusty_lantern"
    gold = g.gold(g.player)
    set_gold(g.chars["brannoc"], 150)  # rewards come out of the giver's own pack
    g.add_item(g.chars["brannoc"], "club")
    # junk needs/rewards are dropped; gold is capped; quest items can't be rewards
    llm.reply = ("Please help.\n[quest:Bread Run | Bring Oswin my rations and see the temple. | give rations to oswin; visit temple_of_dawn; "
                 "kill nobody_real | 500 gold, club, jade_toad]")
    res = g.handle("/talk brannoc need work?")
    out = texts(res)
    assert "New quest: Bread Run" in out
    assert [st for t, st in res if t.startswith("Brannoc Teel: Please help.")][0].endswith("!")  # the quest line is highlighted
    q = g.state["quests"][0]
    assert [n["type"] for n in q["needs"]] == ["give", "visit"] and q["reward"] == {"gold": 100, "items": ["club"]}
    llm.reply = "[quest:Another | x | visit frogmire | 5 gold]"
    res = g.handle("/say more?")
    assert len(g.state["quests"]) == 1  # one open quest per giver
    assert not any(st.endswith("!") for _, st in res)  # no new quest, no highlight
    win = g.quest_window()
    assert "[ ] Give Rations to Oswin Mudd" in texts(win["lines"])
    # do it: requirements are checked by the game, not the LLM
    g.add_item(g.player, "rations")
    g.player["location"] = "harrowgate_cemetery"
    g.handle("/bye")
    g.handle("/give rations to oswin")
    g.player["location"] = "harrowgate_square"
    assert q["status"] == "active"
    g.handle("/go temple")
    assert q["status"] == "ready"
    g.player["location"] = "rusty_lantern"
    assert "rewards you: 100 gold, Club" in texts(g.handle("/look"))
    assert q["status"] == "done" and g.gold(g.player) == gold + 100
    assert "[DONE]" in texts(g.quest_window()["lines"])
    assert "MAIN QUEST: The Unpaid Tithe  [ACTIVE]" in texts(g.quest_window()["lines"])
    assert "[ ] Give Tithe Coffer to Sister Maren" in texts(g.quest_window()["lines"])


def test_sealed_doors_braziers_and_traps():
    g, _ = new_game("kelemvor")
    for cid in ("crypt_zombies", "chapel_skeletons", "flameskull", "raging_zombie", "wolf_spiders"):
        g.chars[cid]["aggressive"] = False  # walk through without fights
    engine.d20 = lambda adv=0: (20, "d20[20]")
    g.handle("/go stairs")
    g.handle("/go north")
    out = texts(g.handle("/go north"))  # the north door stays shut until the chapel key turns
    assert g.loc_id() == "crypt_intersection" and "no handle" in out and "(sealed)" in texts(g.handle("/look")), out
    g.handle("/go west")
    g.handle("/go chapel")
    assert "will not come out" in texts(g.handle("/take {BSK}"))  # a fixed object: used where it is
    hp = g.chars["chapel_skeletons"]["hp"]
    g.handle("/use {RSS}")  # brazier: holy fire burns the undead here
    assert g.chars["chapel_skeletons"]["hp"] < hp and g.chars["chapel_skeletons"]["race"] == "Undead"
    assert "already burns" in texts(g.handle("/use {RSS}"))
    g.player["hp"] = g.player["max_hp"]
    out = texts(g.handle("/use {BSK}"))  # turning the key: spike trap on the stairs, then the door opens
    assert "stone door grinds open" in out and not g.locs["crypt_intersection"]["exits"]["north"].get("locked"), out
    g.handle("/go south")
    g.handle("/go east")
    g.handle("/go north")
    assert g.loc_id() == "warded_hall"
    engine.d20 = lambda adv=0: (1, "d20[1]")  # failed save on the pit ledge: never drops you below 1 HP out of combat
    g.player["hp"] = 2
    g.handle("/go down")
    g.handle("/go chamber")
    assert g.loc_id() == "warded_chamber" and g.player["hp"] == 1
    g.handle("/go door")
    assert g.loc_id() == "warded_chamber"  # the wards hold
    assert "skitters" in texts(g.handle("/use {RSS}"))  # DEX check failed: try again
    engine.d20 = lambda adv=0: (20, "d20[20]")
    assert "wards go dark" in texts(g.handle("/use {RSS}"))
    g.handle("/go door")
    assert g.loc_id() == "final_crypt"


def test_locks():
    g, _ = new_game("death_house")
    g.add_item(g.player, "tithe_coffer")
    g.player["location"] = "temple_of_dawn"
    out = texts(g.handle("/give tithe coffer to maren"))
    assert "covenant law" in out and not g.state["completed"]
    g.player["location"] = "sunken_shrine"
    g.chars["chief_gulpmaw"]["alive"] = g.chars["mire_warrior"]["alive"] = False
    assert "witchlight" in texts(g.handle("/take jade toad"))
    # owner scenario completes
    g2, _ = new_game("tithe")
    g2.add_item(g2.player, "tithe_coffer")
    g2.player["location"] = "temple_of_dawn"
    assert "MISSION COMPLETE" in texts(g2.handle("/give tithe coffer to maren"))


def test_death_house_secrets_and_endings():
    engine.d20 = lambda adv=0: (20, "d20[20]")
    other, _ = new_game("tithe")  # the rite is locked to other scenarios
    other.player["location"] = "dh_ritual_chamber"
    assert "no apparitions come" in texts(other.handle("/use altar"))
    g, _ = new_game("death_house")
    # a successful /search opens the secret door; the dollhouse reveals the stairs; bones laid to rest free the ghosts
    g.player["location"] = "dh_library"
    assert g.locs["dh_library"]["exits"]["secret"].get("locked")
    page = g.map_overlay(engine.map_page("Library")[0])
    shown = [l[0] for l in page["art"]["labels"]]
    assert not {"Secret Room", "Secret Stairs", "Ritual Chamber"} & set(shown) and "error" in g.map_find("secret room")
    g.handle("/search")
    assert not g.locs["dh_library"]["exits"]["secret"].get("locked")
    assert "Secret Room" in [l[0] for l in g.map_overlay(page["page"])["art"]["labels"]]
    g.player["location"] = "dh_childrens_room"
    g.handle("/use dollhouse")
    assert not g.locs["dh_attic_storage"]["exits"]["east"].get("locked")
    g.handle("/take rose")
    g.player["location"] = "dh_family_crypts"
    assert "at peace" in texts(g.handle("/use rose remains")) and not g.chars["rose_ghost"]["alive"]
    # deny: climb the dais, walk away -> Lorghoth wakes; destroying it completes the mission and arms the house
    g.player["location"] = "dh_ritual_chamber"
    assert "One must die" in texts(g.handle("/use altar"))
    g.handle("/use wheel")
    out = texts(g.handle("/go portcullis"))
    assert "we awaken thee" in out and g.combat and g.loc_id() == "dh_ritual_chamber"
    g.hurt("lorghoth", 999)
    assert g.state["completed"] and g.state["ending_id"] == "denied"
    g.combat = None
    g.player["location"], g.player["hp"] = "dh_attic_storage", 999
    assert "scythe-blades" in texts(g.handle("/go hall"))
    # appease: a life taken on the dais
    g2, _ = new_game("death_house")
    g2.player["location"] = "dh_ritual_chamber"
    g2.handle("/use altar")
    g2.chars["grick"]["location"] = "dh_ritual_chamber"
    g2.hurt("grick", 999)
    assert g2.state["ending_id"] == "appeased" and g2.chars["lorghoth"]["alive"]
    g3, _ = new_game("death_house")  # before the ending the house lets you walk
    g3.player["location"] = "dh_attic_storage"
    assert "scythe-blades" not in texts(g3.handle("/go hall"))


def test_combat_runs():
    random.seed(3)
    for _ in range(5):
        g, _ = new_game("jadetoad", "wizard")
        g.player["location"] = "frogmire"
        g.handle("/look")  # giant frog is aggressive
        for _ in range(60):
            if not g.combat or g.state["dead"]:
                break
            if g.combat["turn"] == "player":
                g.handle("/cast fire bolt frog")
        assert not g.combat or g.state["dead"]
        assert g.state["dead"] or not g.chars["giant_frog"]["alive"]


def test_spell_slots_levels_and_rest():
    g, _ = new_game("jadetoad", "wizard")
    p = g.player
    assert p["slots"][:2] == [2, 0] and "mana" not in p
    g.handle("/learn shield")  # a wizard writes it into the spellbook first...
    assert "shield" in p["spellbook"] and "shield" not in p["spells"]
    g.handle("/learn shield")  # ...then prepares it
    assert "shield" in p["spells"]
    g.player["location"] = "frogmire"
    g.handle("/look")  # the aggressive giant frog starts a fight
    for _ in range(20):
        if g.combat and g.combat["turn"] == "player":
            g.handle("/cast magic missile frog")
            break
        g.handle("/end")
    assert p["slots"][0] == 1
    g.gain_xp(300)
    assert p["level"] == 2 and p["slots"][0] == 2 and p["max_hp"] > 8  # level 2: three slots, one spent
    g.combat = None
    g.chars["giant_frog"]["alive"] = False
    g.handle("/rest")
    assert p["slots"][0] == 3
    g.handle("/cast magic missile at 3 frog")
    assert "No level 3 spell slot" in texts(g.out)
    assert engine.kill_xp({"max_hp": 135}) == 1800 and engine.kill_xp({"max_hp": 5}) == 10


def test_spell_learning_follows_5e():
    def walk(g):  # one step along any road: travelling ends the after-rest window
        here = g.player["location"]
        g.move("player", next(c for c in g.world["connections"][here] if c != "frogmire"))  # not into the giant frog

    # prepared caster: changes only after a long rest, until they travel or fight
    g, _ = new_game("jadetoad", "cleric")
    p = g.player
    assert p["prep_open"]
    g.handle("/learn bless")
    assert "bless" in p["spells"]
    walk(g)
    g.handle("/forget bless")
    g.handle("/learn healing word")
    assert "bless" in p["spells"] and "healing_word" not in p["spells"]
    g.handle("/forget sacred flame")  # cantrips never swap
    assert "sacred_flame" in p["spells"]
    g.handle("/rest long")
    g.handle("/forget bless")
    assert "bless" not in p["spells"]

    # known caster: one swap per level-up
    g, _ = new_game("jadetoad", "sorcerer")
    p = g.player
    g.handle("/forget thunderwave")
    assert "thunderwave" in p["spells"]
    g.gain_xp(300)
    g.handle("/forget thunderwave")
    assert "thunderwave" not in p["spells"] and p["swaps"] == 0
    g.handle("/learn magic missile")
    g.handle("/forget magic missile")
    assert "magic_missile" in p["spells"]

    # wizard: 6 spells in the book at level 1, +2 a level, scrolls copied for gold and time
    g, _ = new_game("jadetoad", "wizard")
    p = g.player
    assert p["spellbook"] == ["magic_missile"] and p["book_picks"] == 5
    g.gain_xp(300)
    assert p["book_picks"] == 7
    g.items["scroll_shield"] = {"name": "Spell Scroll of Shield", "short": "SSSH", "type": "scroll", "spell": "shield", "magic": True, "value": 50}
    g.add_item(p, "scroll_shield")
    g.add_item(p, "gold", 50 - g.gold(p))
    clock = g.state["clock"]
    g.handle("/copy spell scroll of shield")
    assert "shield" in p["spellbook"] and g.gold(p) == 0 and g.state["clock"] == clock + 120
    assert not any(e["id"] == "scroll_shield" for e in p["inventory"])


def test_conditions_and_concentration():
    import spells
    g, _ = new_game("tithe", "wizard")
    g.gain_xp(6500)  # level 5
    p = g.player
    assert p["level"] == 5 and p["slots"][:3] == [4, 3, 2]
    p["spells"] += ["hold_person", "haste"]
    p["location"] = "rusty_lantern"
    real = spells.d20
    spells.d20 = lambda adv=0: (1, "d20[1]")  # every save fails
    try:
        for _ in range(10):
            if not g.combat or g.combat["turn"] == "player":
                g.handle("/cast hold person brannoc")
                if p["slots"][1] == 2:
                    break
            else:
                g.handle("/end")
    finally:
        spells.d20 = real
    assert "paralyzed" in g.conds(g.chars["brannoc"]) and p["conc"]["spell"] == "hold_person"
    g.end_conc()
    assert "paralyzed" not in g.conds(g.chars["brannoc"]) and not p["conc"]
    g.add_effect("player", "haste", buff={"haste": True}, conc=True)
    assert g.ac(p) == 10 + engine.mod(p["abilities"]["dex"]) + 2


def test_scrolls_follow_the_rules():
    g, _ = new_game("sixfaces", "fighter")
    n = lambda: sum(e["qty"] for e in g.player["inventory"] if e["id"] == "locate_scroll")
    g.handle("/use scroll of locate object ioun stones")
    assert "not on the Fighter spell list" in texts(g.out) and n() == 3
    g, _ = new_game("sixfaces", "wizard")
    g.gain_xp(900)  # level 3: 2nd-level spells are within reach, so no check to read the scroll
    g.handle("/use Scroll of Locate to find ioun stones")
    assert "nothing like that" in texts(g.out) and n() == 2  # 3 miles from the cube: out of range, scroll spent
    g.player["location"] = "cube_armory"
    g.handle("/use scroll of locate object ioun stones")
    assert "Ioun" in texts(g.out) and "vargo" in texts(g.out).lower() and n() == 1


def test_every_spell_resolves():
    random.seed(5)
    g, _ = new_game("jadetoad", "wizard")
    p, frog = g.player, g.chars["giant_frog"]
    p.update(level=20, max_hp=9999, cast_ability="int")
    bad = []
    for sid, sp in g.spells.items():
        p.update(hp=9999, spells=[sid], slots=[9] * 9, location="frogmire", reaction=None)
        frog.update(alive=True, hp=9999, max_hp=9999, effects=[], location="frogmire", attitude=-60)
        for line in (f"/cast {sp['name']} frog", f"/cast {sp['name']}"):
            try:
                if g.combat and g.combat["turn"] != "player":
                    g.handle("/end")
                g.handle(line)
                if g.combat and g.combat["turn"] == "player":
                    g.handle("/end")  # a bonus-action spell leaves the turn open
            except Exception as e:  # noqa: BLE001 - collect every failing spell
                bad.append(f"{sid}: {type(e).__name__} {e}")
                g.combat = None
                break
        g.state["dead"] = False
    assert not bad, bad[:10]


def test_item_enchantments_and_curses():
    g, _ = new_game("tithe", "fighter")
    p = g.player
    ac, st, hp = g.ac(p), p["abilities"]["str"], p["max_hp"]
    for iid in ("ring_of_protection", "gauntlets_of_ogre_power", "flame_tongue", "berserker_axe", "idol_of_torpor"):
        g.add_item(p, iid)
    g.handle("/look")
    assert g.ac(p) == ac + 1 and p["abilities"]["str"] == 19 and g.save_bonus(p)[0] == 1  # carried: ring, gauntlets
    assert "CURSED" in texts(g.out) and "Torpor" in texts(g.out)  # the idol bites as soon as it's carried
    g.handle("/drop sleeping idol")
    assert any(e["id"] == "idol_of_torpor" for e in p["inventory"])
    g.handle("/equip flame tongue")
    assert "2d6" not in g.player_attack()["damage"]  # idol, ring, gauntlets fill the 3 attunement slots
    g.handle("/drop ring of protection")
    assert "2d6" in g.player_attack()["damage"] and g.ac(p) == ac
    g.handle("/equip berserker axe")
    g.handle("/look")
    assert p["max_hp"] == hp + 1  # axe attuned in place of the sword: +1 HP per level
    g.handle("/unequip berserker axe")
    assert "cursed" in texts(g.out) and p["equipped"]["main_hand"] == "berserker_axe"
    g.sp_cure("remove_curse", "", 3)
    g.handle("/unequip berserker axe")
    assert p["equipped"]["main_hand"] is None
    g.handle("/drop sleeping idol")
    assert not any(e["id"] == "idol_of_torpor" for e in p["inventory"])
    g.handle("/drop gauntlets")
    g.handle("/look")
    assert p["abilities"]["str"] == st


def test_llm_dialogue_tags_and_cap():
    g, d = new_game("tithe", llm=FakeLLM())
    g.player["location"] = "rusty_lantern"
    g.chars["brannoc"]["attitude"] = 40  # needs 26 (trust 6) to be persuaded to hand over rations
    engine.d20 = lambda adv=0: (20, "d20[20]")
    before = g.chars["brannoc"]["attitude"]
    out = g.handle("/talk brannoc any news?")
    assert g.chars["brannoc"]["attitude"] == before + 3  # +50 clamped by fixed volatility 3
    assert any(e["id"] == "rations" for e in g.player["inventory"])
    assert "[attitude" not in texts(out)
    mem = (Path(d) / "characters/brannoc/memory/characters/player")
    assert "polite" in " ".join(f.read_text() for f in mem.glob("play_*.md"))
    g.handle("/scene")
    ov = g.overlay
    assert ov["kind"] == "full" and "o.o" in ov["art"]["art"] and ov["art"]["colors"].startswith(" yw")
    assert "Kitty" not in ov["art"]["art"]  # words are stripped from art


def test_map_is_image_without_player():
    import images
    g, _ = new_game("jadetoad")
    g.handle("/map")
    ov = g.overlay
    assert ov["kind"] == "full" and Path(ov["art"]["image"]).exists() and not ov["caption"]
    rows = images.render(ov["art"]["image"], 60, 20)  # didder; cached after the first call
    assert 0 < len(rows) <= 20 and all(0 < len(r) <= 60 for r in rows)
    assert all(16 <= top <= 255 and (16 <= bot <= 255 or bot == -1) for r in rows for top, bot in r)
    assert len({c for r in rows for cell in r for c in cell}) > 20  # a real, colourful picture
    # PNG decoder round-trip on a tiny 2x1 RGB image with a Paeth-filtered row
    import struct
    import zlib
    raw = bytes([4, 10, 20, 30, 5, 5, 5])  # filter 4 on row 0: pixel 2 = (10+5, 20+5, 30+5)
    chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    assert images.decode_png(png) == [[(10, 20, 30), (15, 25, 35)]]
    # every location is labelled on exactly one map page; labels never overlap on a page
    import vellmoor
    pages = engine.PORTRAITS["maps"]
    for loc in g.world["locations"].values():
        assert sum(l[0] == loc["name"].removeprefix("The ") for m in pages for l in m["labels"]) == 1, loc["name"]
    for m in pages:
        placed = vellmoor.place_labels(m["labels"], 36, 96)
        assert len(placed) == len(m["labels"])
        spans = [(y, x, x + len(t)) for y, x, t in placed]
        assert not any(a[0] == b[0] and a[1] <= b[2] and b[1] <= a[2] for i, a in enumerate(spans) for b in spans[i + 1:])
    # /map opens the page you're on; inside the Iron Cube that's its own page; pages wrap around; /map <name> jumps
    assert ov["page"] == 0 and ov["pages"] == len(pages) >= 2
    g.player["location"] = "cube_armory"
    g.handle("/map")
    assert g.overlay["page"] == 1 and "Iron Cube" in g.overlay["title"] and "Acheron's Armory" in str(g.overlay["art"]["labels"])
    assert g.map_overlay(g.overlay["page"] + 1)["page"] == 2 % len(pages)
    g.handle("/map vale")
    assert g.overlay["page"] == 0
    # map search: by name or code -> the right page with the place highlighted
    r = g.map_find("armory")
    assert r["overlay"]["page"] == 1 and r["overlay"]["highlight"] == "Acheron's Armory"
    code = g.short("locs", "reedwater")
    assert g.map_find(f"[{code}]")["overlay"]["highlight"] == "Reedwater" and g.map_find(code.lower())["overlay"]["page"] == 0
    assert g.map_find("iron cube")["overlay"]["page"] == 1  # a page by its name
    assert "No place" in g.map_find("atlantis")["error"]
    # the island is the way into the Iron Cube page: ask whether to open that page or find the island
    ask = g.map_find("changing island")["ask"]
    assert [o for o, _ in ask] == ["Open the Iron Cube page", "Find The Changing Island on the Vale map"]
    assert ask[0][1]["page"] == 1 and ask[1][1]["page"] == 0 and ask[1][1]["highlight"] == "Changing Island"
    # and the TUI keys: type, Enter, pick 2, Esc closes
    import curses
    tui = vellmoor.TUI.__new__(vellmoor.TUI)
    tui.g, tui.overlay = g, g.map_overlay(0)
    for ch in "changing island\n":
        tui.map_key(ch)
    assert tui.overlay.get("ask") and tui.overlay["page"] == 0
    tui.map_key("2")
    assert tui.overlay["highlight"] == "Changing Island"
    tui.map_key(curses.KEY_RIGHT)
    assert tui.overlay["page"] == 1 and not tui.overlay["highlight"]
    tui.map_key("\x1b")
    assert tui.overlay is None


def test_portraits_use_images_where_mapped():
    g, _ = new_game("tithe")
    for cid in engine.PORTRAITS["characters"]:
        assert cid in g.chars and Path(g.portrait(cid)["image"]).exists(), cid
    for cid in g.chars:  # never ASCII art: every character gets a picture
        if cid != "player":
            assert Path(g.portrait(cid)["image"]).exists(), cid
    assert g.portrait("skrill")["image"].endswith(g.seed["scenarios"]["jadetoad"]["portraits"]["skrill"])  # the scenario's pick
    g.chars["imp_x"] = {"name": "Summoned Imp", "kind": "monster", "class": "Imp", "description": "a tiny devil", "location": "x"}
    assert "/monsters/" in g.portrait("imp_x")["image"]  # nobody picked one: a monster stand-in
    assert Path(g.dm_avatar()["image"]).exists()


def test_item_match_ignores_trailing_words():
    g, _ = new_game("sixfaces")
    inv = g.player["inventory"]
    assert g.match_item("Scroll of Locate to find sister Maren", inv)["id"] == "locate_scroll"
    assert g.match_item("scroll", inv)["id"] == "locate_scroll"
    assert g.match_item("banana split", inv) is None
    assert g.persuasion_outcome("nameless_monodrone")["show"][0][0].find("can't be persuaded") < 0  # a follower, not a monster


def test_equip_and_help():
    g, _ = new_game("tithe")
    g.handle("/equip handaxe main")
    assert g.player["equipped"]["main_hand"] == "handaxe"
    g.handle("/help")
    assert g.overlay["kind"] == "window" and any(t.startswith("/inventory") for t, _ in g.overlay["lines"])
    g.handle("/look")
    assert g.overlay is None
    assert "Longsword" in texts(g.handle("/inventory"))


def test_say_explain_and_art_cache():
    g, d = new_game("tithe", llm=FakeLLM())
    g.player["location"] = g.chars["skrill"]["location"] = "rusty_lantern"
    assert "Aye" in texts(g.handle("/say skrill evening"))
    assert not (Path(d) / "art/portrait_skrill.json").exists() and g.focus == "skrill"  # a picture, never LLM art
    assert "Longsword" in texts(g.handle("/explain {LON}")) and "Longsword" in texts(g.handle("/explain longsword"))
    assert "Usage" in texts(g.handle("/explain 1"))  # slot numbers are gone: codes instead
    assert g.state["prompts"][-1] == "/explain 1"
    assert "{LON} Longsword" in texts(g.handle("/inventory"))
    (Path(d) / "art").mkdir(exist_ok=True)
    (Path(d) / "art/scene_x.json").write_text("{}")
    engine.build_world(d)  # new game keeps generated art
    assert (Path(d) / "art/scene_x.json").exists()
    assert engine.strip_words("Hello ~~ www VVV ab") == "      ~~ www VVV ab"


def test_tab_complete():
    from vellmoor import complete
    assert complete("/inve")[0] == "/inventory "
    assert complete("/he")[0] == "/help "
    b, hint, cyc = complete("/d")  # many matches: cycles
    assert b == cyc[0] and "/dodge" in hint
    assert complete(b, cyc)[0] == cyc[1]
    assert complete(cyc[-1], cyc)[0] == cyc[0]
    assert complete("/zz")[1] == "  (no match)"
    assert complete("hello")[0] == "hello"


def test_dm_box_does_not_repeat_the_place():
    import vellmoor
    g, _ = new_game("death_house")
    t = vellmoor.TUI.__new__(vellmoor.TUI)
    t.g, t.dm, t.dlg, t.sys, t.voice = g, [], [], [], type("V", (), {"on": False, "stop": lambda s: None})()
    t.type_out = lambda *a, **k: None
    places = lambda: [m for m in t.dm if m[1] == "place"]
    t.run("/look")
    t.run("/look")  # nothing changed
    assert len(places()) == 1
    g.player["location"] = "harrowgate_square"
    t.run("/look")  # a different place is described
    assert len(places()) == 2


def test_voice_reads_cited_character_lines():
    import vellmoor
    g, _ = new_game("tithe")
    played = []
    t = vellmoor.TUI.__new__(vellmoor.TUI)
    t.g, t.voices = g, vellmoor.voice.assign(g.chars)
    t.voice = type("V", (), {"play": lambda self, c: played.extend(c)})()
    t.speak([(g.cite("Wick: Oi, mister! *grins* You new?"), "npc:10")], scene_changed=False)
    assert [c[0] for c in played] == ["Oi, mister! You new?"] and played[0][1] == t.voices["wick"]


def test_fight_summary_becomes_place_memory_npcs_get():
    g, d = new_game("tithe")
    g.player["location"] = g.chars["pell"]["location"] = g.chars["brannoc"]["location"] = "rusty_lantern"
    g.start_combat(["pell"], by="player")
    g.hurt("pell", 999)
    g.next_turn()
    said = texts(g.out)
    assert g.combat is None and "Fight summary: You started the fight at The Rusty Lantern" in said and "killed Pell" in said, said
    mem = engine.read_place_memory(d, "rusty_lantern")
    assert mem and g.player["name"] + " started the fight" in mem[-1] and "killed Pell" in mem[-1], mem
    assert mem[-1] in g.npc_prompt("brannoc", "what happened to pell?")
    g.chars["captain_varn"]["location"] = "rusty_lantern"
    g.start_combat(["captain_varn"])
    g.cmd_go("square") if g.combat["turn"] == "player" else None
    if g.combat is None and g.player["hp"] > 0:
        assert "fled" in engine.read_place_memory(d, "rusty_lantern")[-1]


def test_relationships_ripple_to_friends_and_foes():
    g, d = new_game("jadetoad")
    rel = json.loads((Path(d) / "relationships.json").read_text())
    assert rel["npcs"]["nessa"]["chief_gulpmaw"] == -80 and "pell" in rel["player"]
    nessa, fennick, warrior = (g.chars[c]["attitude"] for c in ("nessa", "elder_fennick", "mire_warrior"))
    g.player["location"] = g.chars["chief_gulpmaw"]["location"]
    g.start_combat(["chief_gulpmaw"], by="player")
    g.hurt("chief_gulpmaw", 999)
    assert g.chars["nessa"]["attitude"] > nessa and g.chars["elder_fennick"]["attitude"] > fennick  # his foes warm to you
    assert g.chars["mire_warrior"]["attitude"] < warrior  # his own people don't
    assert "Word spreads" not in texts(g.out)  # silent: nessa remembers why, and can say so if asked
    assert any("Chief Gulpmaw" in m and "better" in m for m in g.read_memories("nessa", "characters", "player"))
    g.save()
    g2 = engine.Game(d)
    assert g2.chars["nessa"]["attitude"] == g.chars["nessa"]["attitude"]
    assert json.loads((Path(d) / "relationships.json").read_text())["player"]["nessa"] == g.chars["nessa"]["attitude"]


def test_sell_needs_goodwill_and_agreement():
    g, _ = new_game("tithe")
    g.player["location"] = "rusty_lantern"
    b = g.chars["brannoc"]
    g.add_item(b, "gold", 500)
    g.add_item(g.player, "longsword")  # value 15
    b["attitude"] = 0
    assert "Brannoc Teel: I'll give you 9 gold" in texts(g.handle("/sell longsword to brannoc"))  # 60% at neutral
    gold = g.gold(g.player)
    assert "turn the deal down" in texts(g.handle("no")) and g.gold(g.player) == gold
    b["attitude"] = 100
    assert "give you 15 gold" in texts(g.handle("/sell longsword to brannoc"))  # full value when they love you
    g.handle("/look")  # anything else walks away from the offer
    assert "offer" not in g.state
    g.handle("/sell longsword to brannoc")
    assert "You sell Longsword to Brannoc Teel for 15 gold." in texts(g.handle("yes")) and g.gold(g.player) == gold + 15
    g.add_item(g.player, "longsword")
    b["inventory"] = [x for x in b["inventory"] if x["id"] != "gold"] + [{"id": "gold", "qty": 4}]
    assert "give you 4 gold" in texts(g.handle("/sell longsword to brannoc"))  # capped at what they have
    g.handle("no")
    b["attitude"] = -10
    assert "won't trade with you" in texts(g.handle("/sell longsword to brannoc"))


def test_spells_and_item_magic_have_codes():
    import vellmoor
    g, _ = new_game("jadetoad", "wizard")
    fb, mm, shield = (g.short("magic", s) for s in ("fire_bolt", "magic_missile", "shield"))
    assert g.cite("You hurl a Fire Bolt at it.") == f"You hurl a Fire Bolt <{fb}> at it."
    assert g.cite("Light spills in.") == "Light spills in."  # a one-word spell name opening a sentence is just a word
    assert f"<{shield}>" in g.cite("You cast Shield.") and "<" not in g.cite("You raise your Shield.")
    assert g.find_spell(f"<{mm}> frog", g.player["spells"]) == ("magic_missile", "frog")
    assert vellmoor.complete("/cast <Fire B", game=g)[0] == f"/cast <{fb}> "
    # item magic: an enchantment you've felt completes; a curse you haven't stays hidden
    rot = g.short("magic", "fx:mummy_rot")
    assert not any(c == rot for c, _ in g.candidates("<"))
    g.player["felt_effects"] = ["cursed_ring:mummy_rot"]
    assert any(c == rot for c, _ in g.candidates("<"))
    assert f"<{fb}> = cantrip" in g.facts(f"teach me <{fb}>") and "does NOT exist" in g.facts("teach me <ZZZZ>")


def test_typed_codes_work_as_names():
    g, _ = new_game("death_house")
    g.player["location"] = "greymist_road"
    assert g.match_char("(oh)")[0] == "widow_hesk" and g.match_char("(OH) hello")[0] == "widow_hesk"
    assert "Talk to whom" not in texts(g.handle("/talk (OH)"))
    assert g.focus == "widow_hesk"
    g.handle("/bye")
    assert g.focus is None  # the portrait goes back to showing the place
    g.handle("/go [BVL]")
    assert g.loc_id() == "barovia_village"
    g.player["location"] = "rusty_lantern"
    g.loc()["items"].append({"id": "potion_healing", "qty": 1})
    g.handle("/take {PH}")
    assert any(e["id"] == "potion_healing" for e in g.player["inventory"])


def test_references_barter_and_reach():
    llm = ScriptLLM()
    g, _ = new_game("death_house", llm=llm)
    assert g.cite("Marta (Reed-Cutter) and Nessa Reed") == "Marta (MR) (Reed-Cutter) and Nessa Reed (NR)"  # not inside hyphenated words
    g.player["location"] = "rusty_lantern"
    shorts = [g.short(k, i) for k in ("locs", "chars", "items") for i in g.table(k)]
    assert len(shorts) == len(set(shorts))  # one code, one thing
    # citations: first mention gets its code; a fake code is dropped from LLM text but engine text is left alone
    assert g.cite("Brannoc Teel sells a Potion of Healing at The Rusty Lantern.") == \
        "Brannoc Teel (BT) sells a Potion of Healing {PH} at The Rusty Lantern [RL]."
    assert g.clean_tokens("Go to [ZZZ] and see (BT).") == "Go to  and see (BT)."
    assert g.cite("Ten gold, duckling. Gold is gold.") == "Ten gold {GC}, duckling. Gold is gold."  # gold is an item too
    assert g.cite("Five gold coins.") == "Five gold coins {GC}."
    assert g.cite("(AC 15) [OK]") == "(AC 15) [OK]"
    # facts the LLM gets for the player's references come from the game
    f = g.facts("Have you seen (PQ) or the {TIC}? And [ZZZ]?", "brannoc")
    assert "(PQ) = Pell Quickfinger" in f and "{TIC} = object 'Tithe Coffer'" in f and "[ZZZ]: does NOT exist" in f
    # completion lists: every place; objects you carry or see
    import vellmoor
    assert len(g.candidates("[")) == len(g.locs)
    assert vellmoor.complete("ask about [Salt", game=g)[0] == "ask about [SD] "
    assert ("PH", "Potion of Healing") in g.candidates("{")
    # interaction rule: /do can't touch an object that is neither carried nor here
    assert "neither in your pack nor here" in texts(g.handle("/do polish the {TIC}"))
    # barter: values decide, both sides must hold what they offer
    set_gold(g.player, 5)
    llm.reply = "Deal."
    for trade, ok in (({"npc_gives": [{"item": "RAT", "qty": 1}], "player_gives": [{"item": "GC", "qty": 1}]}, True),
                      ({"npc_gives": [{"item": "HR5F", "qty": 1}], "player_gives": [{"item": "TOR", "qty": 1}]}, False),
                      ({"npc_gives": [{"item": "RAT", "qty": 1}], "player_gives": [{"item": "TIC", "qty": 1}]}, False)):
        before = g.gold(g.player)
        llm.structured = lambda *a, t=trade, **k: {"speech": "Deal.", "trade": t}
        out = texts(g.handle("/talk brannoc trade?"))
        assert ("You trade Gold Coin" in out) == ok, out
    assert g.gold(g.player) == before == 4 and any(e["id"] == "rations" for e in g.player["inventory"])


def test_positions_follow_entries_and_combat():
    g, _ = new_game("tithe")
    assert g.loc_id() == "harrowgate_square"
    g.handle("/go tavern")  # arrive at the tavern's door from the square
    assert g.loc_id() == "rusty_lantern" and g.player["pos"] == g.seed["locations"]["rusty_lantern"]["entries"]["harrowgate_square"]
    shown = g.status()["positions"]
    assert not any(k == "exit" for *_, k in shown) and any(l == "(BT)" for l, *_ in shown)
    # talking: you walk over to them, your party gathers beside you, nobody on top of anyone
    g.chars["pell"]["following"] = True
    g.chars["pell"]["location"] = "rusty_lantern"
    g.handle("/talk brannoc hello")
    me, bt, pq = g.player["pos"], g.pos("brannoc"), g.pos("pell")
    feet = lambda a, b: ((a[0] - b[0]) * 60) ** 2 + ((a[1] - b[1]) * 40) ** 2
    assert feet(me, bt) <= 11 ** 2 and feet(pq, me) <= 11 ** 2 and min(feet(me, bt), feet(pq, me), feet(pq, bt)) >= 4 ** 2
    g.handle("/bye")
    g.chars["pell"]["following"], g.chars["hob_carter"]["alive"] = False, False
    assert ("(HOC)", "dead") in [(l, k) for l, _, _, k in g.status()["positions"]]  # the dead stay, drawn struck out
    # a fight: only the combatants, each at their combat distance; approaching moves you toward them
    g.chars["brannoc"]["pos"] = [0.9, 0.5]
    g.player["pos"] = [0.1, 0.5]
    g.start_combat(["brannoc"], dist=40)
    assert {l for l, *_ in g.status()["positions"]} == {"(YOU)", "(BT)"}
    g.combat["turn"], g.combat["move"], before = "player", 30, g.player["pos"][0]
    g.handle("/approach (BT) 10")
    assert g.player["pos"][0] > before and g.combat["dist"]["brannoc"] == 30
    g.status()
    assert abs(g.feet_between("player", "brannoc") - 30) <= 5
    # gear in a fight: only hands/belt items can be used, and equipping takes your turn
    g.combat["turn"] = "player"
    g.player["equipped"]["belt"] = []
    g.add_item(g.player, "potion_healing", 1)
    assert "only use items on your belt or in your hands" in texts(g.handle("/use potion"))
    out = texts(g.handle("/equip potion belt"))
    assert "took your turn" in out and "potion_healing" in g.player["equipped"]["belt"], out


if __name__ == "__main__":
    real_d20 = engine.d20
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            engine.d20 = real_d20  # undo any test that fixed the dice
            fn()
            print("ok", name)
