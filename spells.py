"""5e spellcasting for Vellmoor: spell slots, XP and levels 1-20, scrolls, conditions, durations and concentration.
Mixed into engine.Game; spell data is seed["spells"] (format: see the fields read below), class tables are seed["progression"].
Combat spells resolve by the rules; utility spells resolve by dice and are narrated by the DM (LLM, or fixed text offline)."""
import random
import re

from dice import d20, double_dice, roll

XP_LEVELS = [0, 300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000, 85000, 100000, 120000, 140000, 165000, 195000,
             225000, 265000, 305000, 355000]
XP_BY_CR = [10, 200, 450, 700, 1100, 1800, 2300, 2900, 3900, 5000, 5900, 7200, 8400, 10000, 11500, 13000, 15000, 18000,
            20000, 22000, 25000, 33000, 41000, 50000, 62000, 75000]
PREPARED = {"cleric", "druid", "paladin", "wizard"}  # prepare from the whole class list; the rest learn a fixed number
RITUAL_CASTERS = {"bard", "cleric", "druid", "wizard"}
MARTIAL_EXTRA = {"barbarian", "monk", "paladin", "ranger"}  # Extra Attack at 5th level (fighters use their table)
SKIP_TURN = {"paralyzed", "stunned", "unconscious", "petrified", "incapacitated", "banished", "polymorphed", "charmed"}
ATTACKS_DISADV = {"blinded", "poisoned", "frightened", "restrained", "prone"}
HIT_ADV = {"paralyzed", "stunned", "unconscious", "restrained", "blinded", "petrified"}
SCROLL_DC = [13, 13, 13, 15, 15, 17, 17, 18, 18, 19]  # DMG spell scroll save DC by spell level (attack bonus = DC - 8)
FILLER = {"to", "find", "on", "at", "for", "the", "a", "an", "locate", "into", "upon", "with", "toward", "towards"}
GIFT_COST = {3: 300, 5: 500, 7: 1000, 9: 25000}  # diamonds consumed by revive spells, by spell level


def mod(score):
    return (score - 10) // 2


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def pick(table, n):
    """Value for the largest level key <= n (or the smallest key)."""
    keys = sorted(int(k) for k in table)
    return table[str(max([k for k in keys if k <= n] or keys[:1]))]


def with_mod(expr, m):
    e = str(expr).replace("MOD", str(m)).replace(" ", "")
    return re.sub(r"\+-", "-", re.sub(r"--", "+", e))


def kill_xp(ch):
    """5e XP for defeating a creature: its 'xp' field, else the CR its hit points suggest (DMG defensive CR table)."""
    if "xp" in ch:
        return ch["xp"]
    hp = ch.get("max_hp", 1)
    for cap, xp in ((6, 10), (35, 25), (49, 50), (70, 100)):
        if hp <= cap:
            return xp
    cr = 1 + (hp - 71) // 15 if hp <= 355 else 20 + (hp - 356) // 45
    return XP_BY_CR[min(cr, len(XP_BY_CR) - 1)]


class Spellcasting:
    # ---------- tables ----------
    def prog(self, p=None):
        return self.seed["progression"][(p or self.player)["class_id"]]

    def max_slots(self, p=None):
        p = p or self.player
        pr, lv = self.prog(p), p["level"]
        s = list(pr["slots"][lv - 1])
        for i, n in enumerate(pr.get("arcanum", [[0] * 4] * 20)[lv - 1]):  # warlock: one 6th-9th spell per long rest
            s[5 + i] += n
        return s

    def max_spell_level(self, p=None):
        return max([i + 1 for i, n in enumerate(self.max_slots(p)) if n] or [0])

    def cast_mod(self, p=None):
        p = p or self.player
        return mod(p["abilities"][p["cast_ability"]]) if p.get("cast_ability") else 0

    def caps(self, p=None):
        """(cantrips, levelled spells) the character may know or have prepared."""
        p = p or self.player
        pr, lv, cid = self.prog(p), p["level"], p["class_id"]
        if not self.max_spell_level(p) and not pr["cantrips"][lv - 1]:
            return 0, 0
        if pr["known"]:
            n = pr["known"][lv - 1]
        elif cid == "paladin":
            n = max(1, self.cast_mod(p) + lv // 2) if self.max_spell_level(p) else 0
        else:
            n = max(1, self.cast_mod(p) + lv)
        return pr["cantrips"][lv - 1], n

    def learnable(self, p=None):
        p = p or self.player
        top, book = self.max_spell_level(p), p.get("spellbook")  # a wizard prepares levelled spells only from their book
        return [s for s, sp in self.spells.items() if p["class_id"] in sp["classes"] and sp["level"] <= top
                and (sp["level"] or self.caps(p)[0]) and (not sp["level"] or book is None or s in book)]

    def spell_rules(self):
        """5e spell learning state (also brings older saves up to date):
        prep_open - prepared casters may change prepared spells (after a long rest, until they travel or fight);
        swaps     - known casters may replace one known spell (granted at each level-up);
        spellbook / book_picks - a wizard's book and the free spells still to write in (6 at level 1, +2 a level)."""
        p = self.player
        if "prep_open" in p:
            return
        p["prep_open"], p["swaps"] = True, 0
        if p["class_id"] == "wizard":
            p["spellbook"] = [s for s in p["spells"] if self.spells[s]["level"]]
            p["book_picks"] = max(0, 6 - len(p["spellbook"])) + 2 * (p["level"] - 1)

    def migrate_player(self):
        """Saves from before spell slots: mana -> slots, add XP/effects."""
        p = self.player
        if "slots" in p:
            return
        for k in ("mana", "max_mana"):
            p.pop(k, None)
        p.update(xp=p.get("xp", 0), temp_hp=0, effects=[], conc=None, reaction=None, hit_dice=p["level"])
        p["spells"] = [s for s in p.get("spells", []) if s in self.spells]
        p["slots"] = self.max_slots()

    # ---------- XP and levels ----------
    def gain_xp(self, n, why=""):
        p = self.player
        p["xp"] = p.get("xp", 0) + n
        self.say(f"+{n} XP{why}. ({p['xp']}" + (f"/{XP_LEVELS[p['level']]})" if p["level"] < 20 else ")"), "good")
        while p["level"] < 20 and p["xp"] >= XP_LEVELS[p["level"]]:
            self.level_up()

    def swings(self, p=None):
        """Weapon attacks per /attack from class and level (Extra Attack)."""
        p = p or self.player
        lv = p["level"]
        return 1 + max(self.prog(p)["extra_attacks"][lv - 1], int(p["class_id"] in MARTIAL_EXTRA and lv >= 5))

    def level_up(self):
        """Raise a level and tell the player, in the game log, everything it unlocked."""
        p, c = self.player, self.seed["classes"][self.player["class_id"]]
        old, old_caps, old_top, old_prof, old_swings = self.max_slots(), self.caps(), self.max_spell_level(), p["proficiency"], self.swings()
        old_pool = set(self.learnable())
        p["level"] += 1
        gain = max(1, c["hit_die"] // 2 + 1 + mod(p["abilities"]["con"]))
        p["max_hp"] += gain
        p["hp"] += gain
        p["hit_dice"] = p.get("hit_dice", 0) + 1
        p["proficiency"] = self.prog()["prof"][p["level"] - 1]
        new = self.max_slots()
        p["slots"] = [min(n, s + max(0, n - o)) for s, o, n in zip(p["slots"], old, new)]
        caps, top = self.caps(), self.max_spell_level()
        say = lambda t: self.say("  + " + t, "good")
        self.say(f"*** LEVEL UP! You are now a level {p['level']} {p['class']}. ***  Unlocked:", "good")
        say(f"Max HP +{gain} (now {p['max_hp']}), and +1 hit die for short rests ({p['hit_dice']}).")
        if p["proficiency"] != old_prof:
            say(f"Proficiency bonus +{p['proficiency']}: better attacks, skill checks, saves and spell DCs.")
        if self.swings() > old_swings:
            say(f"Extra Attack: each /attack now strikes {self.swings()} times.")
        if top > old_top:
            fresh = sorted(self.spells[s]["name"] for s in self.learnable() if self.spells[s]["level"] == top) if p["class_id"] != "wizard" else []
            say(f"Level {top} spells: you can now cast them" + (f" - {len(fresh)} new on your list, e.g. {', '.join(fresh[:4])}." if fresh else "."))
        if new != old and any(n < o for o, n in zip(old, new)):  # warlock pact slots all move up a level
            say(f"Pact Magic: your spell slots are now level {top} ({self.slot_text()}); a short rest refills them.")
        elif new != old:
            more = ", ".join(f"+{n - o} level {i + 1}" for i, (o, n) in enumerate(zip(old, new)) if n > o)
            say(f"Spell slots: {more} (now {self.slot_text()}).")
        if caps[0] > old_caps[0]:
            say(f"Cantrips: you may know {caps[0]} (+{caps[0] - old_caps[0]}): /learn <cantrip>.")
        if caps[1] > old_caps[1]:
            say(f"Spells: you may {'prepare' if p['class_id'] in PREPARED else 'know'} {caps[1]} (+{caps[1] - old_caps[1]}): /learn <spell>"
                + (" after a long rest." if p["class_id"] in PREPARED else "."))
        if self.prog()["known"] and top and any(self.spells[s]["level"] for s in p["spells"]):  # nothing to swap yet otherwise
            p["swaps"] = 1  # unused swaps don't carry over: 5e lets you replace one spell "when you gain a level"
            say("Swap one known spell: /forget it, then /learn another (this level only).")
        if p["class_id"] == "wizard":
            p["book_picks"] = p.get("book_picks", 0) + 2
            say(f"Two new spells for your spellbook ({p['book_picks']} free): /spells all, then /learn <spell>.")
        elif top and set(self.learnable()) - old_pool and top == old_top:
            say(f"New spells on your list: {', '.join(sorted(self.spells[s]['name'] for s in set(self.learnable()) - old_pool)[:4])}.")
        if p["level"] < 20:
            self.say(f"  Next level at {XP_LEVELS[p['level']]} XP.", "dim")

    def slot_text(self):
        p, mx = self.player, self.max_slots()
        return "  ".join(f"L{i + 1} {p['slots'][i]}/{n}" for i, n in enumerate(mx) if n) or "none"

    # ---------- effects, conditions, concentration ----------
    def fx(self, ch):
        return ch.setdefault("effects", [])

    def conds(self, ch):
        return {e["condition"] for e in ch.get("effects", []) if e.get("condition")}

    def buffs(self, ch, key):
        return [e["buff"][key] for e in ch.get("effects", []) if e.get("buff", {}).get(key)] + self.has_mod(ch, key)

    def debuffs(self, ch, key):
        return [e["debuff"][key] for e in ch.get("effects", []) if e.get("debuff", {}).get(key)]

    def ac_mods(self, ch, base, unarmored=True):
        bases = [b for b in self.buffs(ch, "ac_base")] if unarmored else []
        dexm = mod(ch["abilities"]["dex"])
        ac = max([base] + [b + dexm for b in bases]) + sum(self.buffs(ch, "ac")) + 2 * bool(self.buffs(ch, "haste")) \
            + (sum(self.has_mod(ch, "ac_unarmored")) if unarmored else 0)
        return ac + sum(self.debuffs(ch, "ac")) - 2 * ("slowed" in self.conds(ch))

    def roll_bonus(self, ch, key):
        """Bless/bane-style dice added to a roll: (total, text)."""
        n, parts = 0, []
        for d in self.buffs(ch, key) + (self.debuffs(ch, key) if key == "attack_dice" else []):
            v, _ = roll(d)
            n += v
            parts.append(f"{v:+d}")
        return n, "".join(parts)

    def add_effect(self, cid, sid, by="player", **kw):
        sp = self.spells[sid]
        dur = sp.get("duration", 0)
        e = {"spell": sid, "name": sp["name"], "by": by, "rounds": dur if dur else 1, "conc": bool(sp.get("concentration")), **kw}
        self.fx(self.chars[cid]).append(e)
        return e

    def end_effect(self, cid, e, why="ends"):
        ch = self.chars.get(cid)
        if not ch or e not in ch.get("effects", []):
            return
        ch["effects"].remove(e)
        label = "Your" if cid == "player" else f"{ch['name']}'s"
        if e.get("condition"):
            self.say(f"{label} {e['name']} ({e['condition']}) {why}.", "combat")
        elif cid == "player":
            self.say(f"{e['name']} {why}.", "dim")
        if e.get("prev_attitude") is not None and ch.get("alive"):
            ch["attitude"] = min(ch["attitude"], e["prev_attitude"] - 20)
            self.add_memory(cid, "characters", "player", f"{self.player['name']} bewitched me with magic. The charm has worn off and I resent it.")
        if e.get("summon"):
            self.unsummon(e["summon"])

    def end_conc(self, why="ends"):
        p = self.player
        sid = (p.get("conc") or {}).get("spell")
        p["conc"] = None
        if not sid:
            return
        self.say(f"Your concentration on {self.spells[sid]['name']} {why}.", "combat")
        for cid, ch in list(self.chars.items()):
            for e in list(ch.get("effects", [])):
                if e["spell"] == sid and e["by"] == "player" and e["conc"]:
                    self.end_effect(cid, e)

    def tick(self, rounds):
        """Time passes (in 6-second rounds): effects run out."""
        for cid, ch in list(self.chars.items()):
            for e in list(ch.get("effects", [])):
                if e["rounds"] > 0:
                    e["rounds"] -= rounds
                    if e["rounds"] <= 0:
                        self.end_effect(cid, e, "wears off")
        p = self.player
        if p.get("conc") and not any(e["spell"] == p["conc"]["spell"] and e["conc"] for ch in self.chars.values()
                                     for e in ch.get("effects", [])):
            p["conc"] = None

    def tick_clock(self):
        """Out of combat, effects expire with the game clock (1 minute = 10 rounds)."""
        now = self.state.get("clock", 0)
        last = self.state.get("fx_clock", now)
        self.state["fx_clock"] = now
        if not self.combat and now > last:
            self.tick((now - last) * 10)
            self.regen_items(last, now)

    def conc_check(self, dmg):
        p = self.player
        if not p.get("conc") or dmg <= 0:
            return
        dc = max(10, dmg // 2)
        flat, adv = self.save_bonus(p, "con")
        nat, txt = d20(adv)
        b, btxt = self.roll_bonus(p, "save_dice")
        sv = nat + mod(p["abilities"]["con"]) + (p["proficiency"] if p["class_id"] in ("fighter", "barbarian", "sorcerer") else 0) + b + flat
        if sv < dc:
            self.end_conc(f"breaks (CON save {txt}{btxt}={sv} vs DC {dc})")
        else:
            self.say(f"You hold your concentration (CON save {sv} vs DC {dc}).", "dim")

    def damage_player(self, dmg, by=None, weapon=True, dtype=None, ranged=False):
        """All damage to the player: resistances/vulnerabilities, temp HP, readied reactions, concentration, unconsciousness."""
        p = self.player
        res = self.buffs(p, "resist")
        if any("all" in r or (dtype in r if dtype else weapon and {"bludgeoning", "piercing", "slashing"} & set(r)) for r in res) \
                or (ranged and self.has_mod(p, "ranged_resist")):
            dmg //= 2
            self.say(f"(resisted: {dmg})", "dim")
        elif dtype and any(dtype in v for v in self.has_mod(p, "vulnerable")):
            dmg *= 2
            self.say(f"(vulnerable to {dtype}: {dmg})", "err")
        rx = p.get("reaction") and self.spells.get(p["reaction"])
        if rx and dmg and rx.get("buff", {}).get("resist") and self.spend_reaction():
            dmg //= 2
            self.say(f"{rx['name']}! You take only {dmg}.", "good")
        if p.get("temp_hp") and dmg:
            soak = min(p["temp_hp"], dmg)
            p["temp_hp"] -= soak
            dmg -= soak
            self.say(f"(temporary HP absorb {soak})", "dim")
        before = p["hp"]
        p["hp"] = max(0, p["hp"] - dmg)
        if p["hp"] == 0 and before > 0:
            if dmg - before >= p["max_hp"]:  # 5e massive damage rule
                self.die()
                return
            if self.combat:
                self.combat["death"] = [0, 0]
            self.say("You fall unconscious! You'll make death saving throws on your turns.", "err")
            self.end_conc("ends as you fall")
        elif p["hp"] > 0:
            self.conc_check(dmg)
            if dmg:
                self.berserk_check()
        if rx and by and by in self.chars and p["hp"] > 0 and rx.get("damage_at_slot_level") and not rx.get("buff") \
                and self.chars[by]["alive"] and self.spend_reaction():
            self.say(f"You answer with {rx['name']}!", "good")
            self.hit_target(by, p["reaction_spell"], p["reaction_slot"], *self.cast_stats(None))

    def spend_reaction(self):
        p = self.player
        sid = p.get("reaction")
        lv = self.spells[sid]["level"]
        slot = next((i for i in range(lv, 10) if p["slots"][i - 1] > 0), None) if lv else 0
        p["reaction"] = None
        if slot is None:
            self.say(f"You reach for {self.spells[sid]['name']}, but have no slot left.", "err")
            return False
        if slot:
            p["slots"][slot - 1] -= 1
        p["reaction_spell"], p["reaction_slot"] = sid, slot or 1
        return True

    def shield_reaction(self, total):
        """A readied Shield-type reaction when an attack would hit: returns True if it now misses."""
        p = self.player
        rx = p.get("reaction") and self.spells.get(p["reaction"])
        if not rx or not rx.get("buff", {}).get("ac") or not self.spend_reaction():
            return False
        self.add_effect("player", p["reaction_spell"], buff=rx["buff"])
        self.say(f"{rx['name']}! A shimmering barrier springs up (AC {self.ac(p)}).", "good")
        return total < self.ac(p)

    # ---------- summons ----------
    def summon(self, sid, slot):
        sp, cb = self.spells[sid], self.combat
        spec = sp["summon"]
        m, atk = self.cast_mod(), self.player["proficiency"] + self.cast_mod()
        made = []
        for i in range(spec.get("count", 1)):
            cid = f"summon_{sid}_{i}"
            self.unsummon(cid)
            hp = spec["hp"] + spec.get("upcast_hp", 0) * (slot - sp["level"])
            attacks = [{"name": a["name"], "to_hit": atk if a.get("to_hit") in ("SPELL", None) else int(a["to_hit"]),
                        "damage": with_mod(a["damage"], m), "range": a.get("range", 5), "long": a.get("range", 5)}
                       for a in spec.get("attacks", [])]
            self.chars[cid] = {"id": cid, "name": spec["name"] + (f" {i + 1}" if spec.get("count", 1) > 1 else ""), "kind": "monster",
                               "summon": True, "location": self.loc_id(), "abilities": {a: 10 for a in ("str", "dex", "con", "int", "wis", "cha")},
                               "ac": spec["ac"], "hp": hp, "max_hp": hp, "attacks": attacks, "alive": True, "attitude": 100,
                               "following": True, "speed": 30, "inventory": [], "talkable": False, "fixed": {}, "aggressive": False}
            cb["order"].insert(cb["order"].index("player") + 1, cid)
            cb["allies"].append(cid)
            self.add_effect("player", sid, summon=cid)
            made.append(self.chars[cid]["name"])
        self.say(f"{', '.join(made)} appear{'s' if len(made) == 1 else ''} to fight beside you!", "good")

    def unsummon(self, cid):
        if cid not in self.chars:
            return
        name = self.chars.pop(cid)["name"]
        if self.combat:
            cb = self.combat
            if cid in cb["order"]:
                i = cb["order"].index(cid)
                cb["order"].remove(cid)
                if i <= cb["i"]:
                    cb["i"] -= 1
            for k in ("allies",):
                if cid in cb.get(k, []):
                    cb[k].remove(cid)
            cb["engaged"].pop(cid, None)
        self.say(f"{name} vanishes.", "dim")

    def clear_summons(self):
        for cid in [c for c, ch in self.chars.items() if ch.get("summon")]:
            self.chars.pop(cid)
        for e in list(self.fx(self.player)):
            if e.get("summon"):
                self.player["effects"].remove(e)

    # ---------- combat hooks ----------
    def npc_turn_start(self, cid):
        """Auras and conditions at the start of a foe's turn. Returns False if it loses the turn."""
        c, cb, p = self.chars[cid], self.combat, self.player
        if cid in cb.get("allies", []):
            return True
        for e in list(p.get("effects", [])):
            a = e.get("aura")
            if a and cb["dist"].get(cid, 99) <= a.get("radius", 10):
                self.spell_damage(cid, {**self.spells[e["spell"]], **a}, e.get("slot", 1), *self.cast_stats(None), label=e["name"])
                if not c["alive"]:
                    return False
        cs = self.conds(c)
        if "prone" in cs:
            for e in [e for e in c["effects"] if e.get("condition") == "prone"]:
                c["effects"].remove(e)
            self.say(f"{c['name']} gets back up.", "combat")
        if "turned" in cs:
            cb["dist"][cid] += c.get("speed", 30)
            self.say(f"{c['name']} flees from you in terror!", "combat")
            return False
        skip = cs & SKIP_TURN
        if skip:
            self.say(f"{c['name']} is {', '.join(sorted(skip))} and can't act.", "combat")
            return False
        return True

    def npc_turn_end(self, cid):
        c = self.chars.get(cid)
        if not c:
            return
        for e in list(c.get("effects", [])):
            if e.get("repeat_save") and e.get("save"):
                nat, txt = d20()
                sv = nat + mod(c["abilities"][e["save"]])
                if sv >= e["dc"]:
                    self.end_effect(cid, e, f"ends ({e['save'].upper()} save {txt}={sv} vs DC {e['dc']})")

    def npc_adv(self, cid):
        """Advantage (+1) / disadvantage (-1) for a foe's attack on the player."""
        p, cs = self.player, self.conds(self.chars[cid])
        bad = bool(cs & ATTACKS_DISADV) or bool(self.buffs(p, "foes_disadvantage")) or bool(self.buffs(p, "invisible")) \
            or bool(self.combat and self.combat.get("dodging"))
        return -1 if bad else 0

    def player_turn_start(self):
        """A round has passed: durations, regeneration, repeating spell damage (moonbeam, call lightning...)."""
        self.tick(1)
        p = self.player
        for d in self.buffs(p, "regen"):
            n, _ = roll(with_mod(d, self.cast_mod()))
            p["hp"] = min(p["max_hp"], p["hp"] + n)
            self.say(f"You regenerate {n} HP.", "good")
        for e in list(p.get("effects", [])):
            if e.get("repeat_targets"):
                live = [t for t in e["repeat_targets"] if t in self.foes()]
                for t in live:
                    self.spell_damage(t, self.spells[e["spell"]], e.get("slot", 1), *self.cast_stats(None), label=e["name"])

    def attack_adv(self, cid, melee):
        """Advantage for the player's attack on a foe, from its conditions and your effects."""
        cs, p = self.conds(self.chars[cid]), self.player
        adv = 1 if cs & HIT_ADV or self.buffs(p, "invisible") or self.buffs(p, "advantage") else 0
        if "prone" in cs:
            adv = 1 if melee else -1
        return adv - bool(self.has_mod(p, "attack_disadvantage"))

    def after_attack(self):
        p = self.player
        for e in list(p.get("effects", [])):
            if e.get("buff", {}).get("invisible") and not e["buff"].get("greater"):
                self.end_effect("player", e, "ends as you attack")

    def extra_damage(self, cid):
        """Hex, hunter's mark, divine favor...: dice added to your hits."""
        parts = self.buffs(self.player, "damage_dice") + self.debuffs(self.chars[cid], "marked_dice")
        return "".join(f"+{d}" for d in parts)

    def vulnerable(self, cid, dtype):
        return any(dtype in v for v in self.debuffs(self.chars[cid], "vulnerable"))

    # ---------- spell resolution ----------
    def find_spell(self, text, ids):
        m = re.match(r"\s*<([A-Z][A-Z0-9]{1,4})>\s*", text)  # a typed code: /cast <FB> (OH)
        if m and self.codes()["<"].get(m.group(1)) in ids:
            return self.codes()["<"][m.group(1)], text[m.end():].strip()
        t = norm(text)
        best = None
        for s in ids:
            for a in (norm(s), norm(self.spells[s]["name"])):
                if (t == a or t.startswith(a + " ")) and (not best or len(a) > len(best[1])):
                    best = (s, a)
        return (best[0], t[len(best[1]):].strip()) if best else (None, text)

    def cast_stats(self, scroll_level):
        """(ability mod, save DC, attack bonus). Scrolls above your own power use the scroll's own numbers."""
        p, m = self.player, self.cast_mod()
        if scroll_level is not None and not p.get("cast_ability"):
            return 0, SCROLL_DC[scroll_level], SCROLL_DC[scroll_level] - 8
        return m, 8 + p["proficiency"] + m, p["proficiency"] + m

    def dice(self, sp, key, slot):
        tab = sp.get(key)
        if not tab:
            return None
        if key == "damage_at_character_level" or not sp["level"]:
            return pick(tab, self.player["level"])
        return pick(tab, slot)

    def cmd_spells(self, arg=""):
        p = self.player
        a = norm(arg)
        if a and a != "all" and not a.isdigit():
            sid, _ = self.find_spell(a, list(self.spells))
            if not sid:
                self.say("No such spell.", "err")
                return
            sp = self.spells[sid]
            ct = sp["casting_time"] if isinstance(sp["casting_time"], str) else f"{sp['casting_time']} min"
            lines = [(f"{sp['name']} - {'cantrip' if not sp['level'] else f'level {sp['level']}'} {sp['school']}", "good"),
                     (f"Casting time {ct}   Range {sp['range']} ft   Duration {sp['duration']} rounds"
                      + ("   Concentration" if sp.get("concentration") else "") + ("   Ritual" if sp.get("ritual") else ""), "sys"),
                     (f"Classes: {', '.join(sp['classes'])}   Components: {', '.join(sp.get('components', []))}", "sys"),
                     (sp.get("short", ""), "good"), ("", "sys")]
            lines += [(para, "narr") for para in sp.get("desc", "").split("\n")]
            lines.append(("Text: System Reference Document 5.1 by Wizards of the Coast LLC, CC-BY-4.0." if sp.get("srd")
                          else "(Description written for Vellmoor; not official text.)", "dim"))
            self.overlay = {"kind": "window", "title": sp["name"], "lines": lines}
            return
        if not p.get("cast_ability"):
            self.say(f"{p['class']}s don't cast spells - but anyone can try a scroll of a spell on their class list.", "sys")
            return
        cn, ln = self.caps()
        known = sorted(p["spells"], key=lambda s: (self.spells[s]["level"], s))
        lines = []
        if p.get("conc"):
            lines.append((f"Concentrating on {self.spells[p['conc']['spell']]['name']} (casting another concentration spell ends it)", "combat"))

        def row(sid):
            sp = self.spells[sid]
            ct = sp["casting_time"] if isinstance(sp["casting_time"], str) else f"{sp['casting_time']} min"
            ct = {"bonus": "bonus action"}.get(ct, ct)
            how = f"{ct}, {sp['range']} ft" if sp["range"] else f"{ct}, self"
            return f"  {sp['name']:<26} {how + (', conc.' if sp.get('concentration') else ''):<26} {sp.get('short', '')}"
        cants, lvl = [s for s in known if not self.spells[s]["level"]], [s for s in known if self.spells[s]["level"]]
        lines += [("", "sys")] * bool(lines) + [(f"Cantrips - free, cast as often as you like   ({len(cants)} of {cn} known)", "good")]
        lines += [(row(s), "sys") for s in cants] or [("  none", "dim")]
        lines += [("", "sys"), (f"Spells - each cast uses a slot of its level or higher   ({len(lvl)} of {ln} known)", "good")]
        for lv in sorted({self.spells[s]["level"] for s in lvl}):
            lines.append((f" Level {lv}", "sys"))
            lines += [(row(s), "sys") for s in lvl if self.spells[s]["level"] == lv]
        if not lvl:
            lines.append(("  none", "dim"))
        ex = self.spells[known[0]]["name"].lower() if known else "<spell>"
        lines += [("", "sys"), (f"Cast: /cast <spell> <target>, e.g. /cast {ex}    Details: /spells <name>", "dim")]
        # what this class may change, and when (5e)
        cid = p["class_id"]
        if cid == "wizard":
            lines.append((f"Spellbook: {len(p['spellbook'])} spells, {p.get('book_picks', 0)} free to write in (2 more each level; "
                          "/copy <scroll> adds more for 2 h and 50 gp per level)", "sys"))
        if cid in PREPARED:
            lines.append(("You may change prepared spells now (/learn, /forget) - until you travel or fight." if p.get("prep_open")
                          else "Prepared spells change after a long rest (/rest long).", "combat" if p.get("prep_open") else "sys"))
        elif self.prog()["known"]:
            lines.append((f"You may replace {p.get('swaps', 0)} known spell now (/forget, then /learn)." if p.get("swaps")
                          else "You can replace one known spell each time you gain a level.", "sys"))
        lines.append(("Cantrips can't be swapped once learned.", "dim"))
        if not a:
            lines.append(("Learn new ones: /spells all (or /spells <level>)", "dim"))
        if a:
            lv = int(a) if a.isdigit() else None
            want = lambda s: lv is None or self.spells[s]["level"] == lv

            def group(title, pool):
                nonlocal lines
                lines += [("", "sys"), (title, "good")]
                for l in sorted({self.spells[s]["level"] for s in pool}):
                    lines.append((" Cantrips" if not l else f" Level {l}", "sys"))
                    lines += [(row(s), "dim") for s in sorted(pool) if self.spells[s]["level"] == l]
            pool = [s for s in self.learnable() if s not in known and want(s)]
            verb = "learn (cantrips) or prepare" if cid in PREPARED else "learn"
            group(f"Can {verb} ({len(pool)}): /learn <spell>, /spells <name> for details", pool)
            if cid == "wizard":
                top = self.max_spell_level()
                new = [s for s, sp in self.spells.items() if "wizard" in sp["classes"] and 0 < sp["level"] <= top
                       and s not in p["spellbook"] and want(s)]
                group(f"Can write into your spellbook ({p.get('book_picks', 0)} free): /learn <spell>", new)
        self.overlay = {"kind": "window", "title": "Spells", "lines": lines}

    def cmd_learn(self, arg):
        p = self.player
        if p["class_id"] == "wizard":  # a wizard first writes a new spell into the spellbook
            top = self.max_spell_level()
            new, _ = self.find_spell(arg, [s for s, sp in self.spells.items() if "wizard" in sp["classes"] and 0 < sp["level"] <= top
                                           and s not in p["spellbook"]])
            if new and new not in self.learnable():
                if p.get("book_picks", 0) <= 0:
                    self.say("No free spells left for your spellbook: you gain 2 each level, or /copy a spell scroll into it.", "err")
                    return
                p["spellbook"].append(new)
                p["book_picks"] -= 1
                self.say(f"You write {self.spells[new]['name']} into your spellbook ({p['book_picks']} free left). "
                         "/learn it again to prepare it.", "good")
                return
        sid, _ = self.find_spell(arg, self.learnable())
        if not sid:
            self.say("You can't learn that (not on your class list, or too high level). /spells all", "err")
            return
        if sid in p["spells"]:
            self.say("You already know it.", "err")
            return
        cn, ln = self.caps()
        lv = self.spells[sid]["level"]
        if lv and p["class_id"] in PREPARED and not p.get("prep_open"):
            self.say("You change your prepared spells after a long rest (/rest long), before you travel or fight.", "err")
            return
        have = sum(1 for s in p["spells"] if bool(self.spells[s]["level"]) == bool(lv))
        if have >= (ln if lv else cn):
            self.say(f"You already know as many {'spells' if lv else 'cantrips'} as you can ({have}). /forget one first.", "err")
            return
        p["spells"].append(sid)
        self.say(f"You {'prepare' if p['class_id'] in PREPARED else 'learn'} {self.spells[sid]['name']}.", "good")

    def cmd_forget(self, arg):
        p = self.player
        sid, _ = self.find_spell(arg, p["spells"])
        if not sid:
            self.say("You don't know that spell.", "err")
            return
        if not self.spells[sid]["level"]:
            self.say("A cantrip, once learned, stays with you: it can't be swapped.", "err")
            return
        if p["class_id"] in PREPARED:
            if not p.get("prep_open"):
                self.say("You change your prepared spells after a long rest (/rest long), before you travel or fight.", "err")
                return
        elif p.get("swaps", 0) <= 0:
            self.say("You can replace a known spell only when you gain a level (one per level).", "err")
            return
        else:
            p["swaps"] -= 1
        p["spells"].remove(sid)
        self.say(f"You {'unprepare' if p['class_id'] in PREPARED else 'put out of mind'} {self.spells[sid]['name']}"
                 + (" (it stays in your spellbook)." if p["class_id"] == "wizard" else "."), "sys")

    def cmd_copy(self, arg):
        """Wizard: copy a spell scroll into the spellbook - 2 hours and 50 gp per spell level; the scroll is used up."""
        p = self.player
        if p["class_id"] != "wizard":
            self.say("Only wizards keep a spellbook to copy spells into.", "err")
            return
        iid = next((x["id"] for x in p["inventory"] if self.items[x["id"]].get("type") == "scroll"
                    and norm(arg) in (norm(self.items[x["id"]]["name"]), norm(self.items[x["id"]].get("short", "")), norm(x["id"]))), None)
        if not iid:
            self.say("Copy which spell scroll? (/copy <scroll>)", "err")
            return
        sid = self.items[iid]["spell"]
        sp = self.spells[sid]
        if "wizard" not in sp["classes"]:
            self.say(f"{sp['name']} is not a wizard spell: it can't go in your book.", "err")
        elif sp["level"] == 0 or sp["level"] > self.max_spell_level():
            self.say(f"You can only copy spells of a level you can cast (up to {self.max_spell_level()}).", "err")
        elif sid in p["spellbook"]:
            self.say(f"{sp['name']} is already in your spellbook.", "err")
        elif self.gold(p) < 50 * sp["level"]:
            self.say(f"Copying {sp['name']} needs {50 * sp['level']} gp of rare inks; you have {self.gold(p)}.", "err")
        else:
            self.remove_item(p, "gold", 50 * sp["level"])
            self.remove_item(p, iid)
            p["spellbook"].append(sid)
            self.state["clock"] += 120 * sp["level"]
            self.say(f"You spend {2 * sp['level']} hours and {50 * sp['level']} gp copying {sp['name']} into your spellbook; "
                     f"the scroll is used up. It is now {self.clock_str()}.", "good")

    def cmd_cast(self, arg):
        p = self.player
        sid, rest = self.find_spell(arg, p["spells"])
        if not sid:
            names = ", ".join(self.spells[s]["name"] for s in p["spells"])
            self.say(f"You know: {names}. (/spells)" if names else "You know no spells. (/spells)", "err")
            return
        ritual = bool(re.search(r"\britual\b", rest))
        m = re.search(r"\b(?:at|level|lvl|slot)\s*(\d)\b", rest)
        rest = re.sub(r"\b(?:at|level|lvl|slot)\s*\d\b|\britual\b", "", rest).strip()
        self.cast(sid, rest, int(m.group(1)) if m else None, ritual=ritual)

    def cast(self, sid, rest, want=None, ritual=False, scroll=None):
        """Cast a spell you know (or from a scroll item id). Returns True if it was cast."""
        p, sp, cb = self.player, self.spells[sid], self.combat
        lv, ct = sp["level"], sp["casting_time"]
        if cb:
            if cb["turn"] != "player":
                self.say("It's not your turn.", "err")
                return False
            if isinstance(ct, int):
                self.say(f"{sp['name']} takes {ct} minute{'s' if ct > 1 else ''} to cast - not in the middle of a fight.", "err")
                return False
            if ct == "bonus" and cb.get("bonus_used"):
                self.say("You've already used your bonus action.", "err")
                return False
            if ct == "action" and cb.get("acted"):
                self.say("You've already used your action.", "err")
                return False
            if ct == "action" and lv and cb.get("bonus_spell"):
                self.say("After a bonus-action spell, the only other spell you can cast this turn is a cantrip.", "err")
                return False
        if ritual and (not sp.get("ritual") or cb or p["class_id"] not in RITUAL_CASTERS):
            self.say("You can only cast ritual spells as rituals (bards, clerics, druids and wizards), and not in combat.", "err")
            return False
        slot = 0
        if scroll:
            slot = lv
        elif lv and not ritual:
            ok = [i for i in range(max(lv, want or lv), 10) if p["slots"][i - 1] > 0]
            if want and want < lv:
                self.say(f"{sp['name']} is a level {lv} spell.", "err")
                return False
            if not ok or (want and ok[0] != want):
                self.say(f"No level {want or lv}{'' if want else '+'} spell slot left. ({self.slot_text()}) /rest to recover.", "err")
                return False
            slot = ok[0]
        if ct == "reaction" and not scroll:
            p["reaction"] = sid
            self.say(f"You ready {sp['name']} as your reaction - it triggers by itself (and uses a slot) when the moment comes.", "good")
            return True
        if not self.resolve(sid, rest, slot or lv, scroll):
            return False
        if slot and not scroll:
            p["slots"][slot - 1] -= 1
        if isinstance(ct, int) and not cb:
            self.state["clock"] += ct
        if ritual:
            self.state["clock"] += 10
            self.say("(Cast as a ritual: no slot used, 10 extra minutes.)", "dim")
        if sp.get("attack") or sp.get("save"):
            self.after_attack()
        if self.combat and self.combat.get("turn") == "player" and not self.state.get("dead"):
            if ct == "bonus":
                self.combat["bonus_used"] = self.combat["bonus_spell"] = True
                self.say("(Bonus action used - you can still move, attack or cast a cantrip.)", "dim")
            else:
                self.end_player_turn()
        return True

    def resolve(self, sid, rest, slot, scroll):
        sp = self.spells[sid]
        spec, tgt = sp.get("special"), sp.get("target", "none")
        stats = self.cast_stats(sp["level"] if scroll else None)
        if spec == "charm_social" and not self.combat:
            return self.charm_social(sid, rest, stats)
        if spec and spec not in ("sleep_pool", "power_word", "charm_social"):
            return getattr(self, f"sp_{spec}")(sid, rest, slot)
        dmg = sp.get("damage_at_slot_level") or sp.get("damage_at_character_level")
        harmful = tgt in ("enemy", "enemies") or (tgt == "creature" and (sp.get("attack") or sp.get("save") or dmg or sp.get("condition")
                                                                       or sp.get("debuff")) and not sp.get("heal_at_slot_level"))
        if harmful or spec in ("sleep_pool", "power_word", "charm_social"):
            return self.harm(sid, rest, slot, stats)
        if sp.get("summon"):
            if not self.combat:
                self.say(f"{sp['name']} calls an ally to fight - cast it once a fight begins.", "err")
                return False
            self.start_conc(sid)
            self.summon(sid, slot)
            return True
        return self.help(sid, rest, slot, stats)

    def start_conc(self, sid):
        p = self.player
        if self.spells[sid].get("concentration"):
            if p.get("conc"):
                self.end_conc("ends - you start concentrating on something else")
            p["conc"] = {"spell": sid}

    def help(self, sid, rest, slot, stats):
        """Beneficial spells on you or allies: heals, temporary HP, buffs, auras."""
        p, sp = self.player, self.spells[sid]
        m = stats[0]
        named, _ = self.match_char(rest, self.here(True)) if rest else (None, "")
        if sp.get("range", 0) == 0:
            named = None
        n = sp.get("max_targets", 1) + sp.get("upcast_targets", 0) * (slot - sp["level"])
        targets = [named or "player"]
        if n > 1:
            targets += [c for c in ["player"] + [c for c in self.here(True) if self.chars[c].get("following")] if c not in targets]
            targets = targets[:n]
        self.start_conc(sid)
        self.say(f"You cast {sp['name']}" + (f" (level {slot} slot)" if sp["level"] and slot > sp["level"] else "") + ".", "good")
        did = False
        for cid in targets:
            t = self.chars[cid]
            who = "You" if cid == "player" else t["name"]
            h = self.dice(sp, "heal_at_slot_level", slot)
            if h and self.can_heal(t):
                n_, txt = roll(with_mod(h, m))
                n_ = max(1, n_)
                t["hp"] = min(t["max_hp"], t["hp"] + n_)
                self.say(f"  {who} heal{'s' if cid != 'player' else ''} {n_} ({txt}). HP {t['hp']}/{t['max_hp']}.", "good")
                did = True
            th = self.dice(sp, "temp_hp_at_slot_level", slot)
            if th:
                v, _ = roll(with_mod(th, m))
                t["temp_hp"] = max(t.get("temp_hp", 0), v)
                self.say(f"  {who} gain{'s' if cid != 'player' else ''} {t['temp_hp']} temporary HP.", "good")
                did = True
            buff = dict(sp.get("buff") or {})
            if sp.get("condition") == "invisible":
                buff["invisible"] = True
            if buff:
                self.add_effect(cid, sid, buff=buff)
                desc = ", ".join(f"{k} {v}" if v is not True else k for k, v in buff.items())
                self.say(f"  {who}: {desc} ({self.dur_text(sp)}).", "good")
                did = True
            if sp.get("aura") and cid == "player":
                self.add_effect("player", sid, aura=sp["aura"], slot=slot)
                self.say(f"  An aura surrounds you ({sp['aura'].get('radius', 10)} ft, {self.dur_text(sp)}).", "good")
                did = True
        if not did:
            self.dm_narrate(sid, rest)
        if p["hp"] > 0 and self.combat:
            self.combat["death"] = [0, 0]
        return True

    def dur_text(self, sp):
        d = sp.get("duration", 0)
        return "instant" if not d else "until dispelled" if d < 0 else f"{d} rounds" if d < 10 else \
            f"{d // 10} min" if d < 600 else f"{d // 600} h"

    def harm(self, sid, rest, slot, stats):
        """Hostile spells: one or more foes, by attack roll or saving throw (starts a fight if needed)."""
        sp = self.spells[sid]
        if sp.get("range") == 0 and sp.get("area") and not rest.strip() and self.combat:
            cid = None
        else:
            cid = self.combat_target(rest)
            if not cid:
                return False
        cb = self.combat
        rng, area = sp.get("range", 0), sp.get("area", 0)
        if rng == 0 and area:
            targets = [f for f in self.foes() if cb["dist"][f] <= 2 * area]  # shortcut: 1-D fight; a self-centred cone/line reaches 2x the stored radius
            if not targets:
                self.say(f"No enemy is within {2 * area} ft of you.", "err")
                return False
        else:
            d = cb["dist"][cid]
            if (rng == 5 or (rng == 0 and not area)) and d > 5:
                self.say(f"{sp['name']} needs touch - {self.chars[cid]['name']} is {d} ft away. /approach first.", "err")
                return False
            if rng > 5 and d > rng:
                self.say(f"{self.chars[cid]['name']} is out of range ({d} ft; {sp['name']} reaches {rng} ft).", "err")
                return False
            targets = [cid] + ([f for f in self.foes() if f != cid and abs(cb["dist"][f] - d) <= area]
                               if sp.get("target") == "enemies" and area else [])
        if "person" in sid:  # hold/charm/dominate person: humanoids only
            immune = [t for t in targets if self.chars[t]["kind"] == "monster"]
            for t in immune:
                self.say(f"{sp['name']} has no hold on {self.chars[t]['name']} - it is no person.", "combat")
            targets = [t for t in targets if t not in immune]
            if not targets:
                return True
        self.start_conc(sid)
        n = sp.get("max_targets", 1) + sp.get("upcast_targets", 0) * (slot - sp["level"])
        self.say(f"You cast {sp['name']}" + (f" (level {slot} slot)" if sp["level"] and slot > sp["level"] else "") + "!", "combat")
        if sp.get("special") == "sleep_pool":
            return self.sleep_pool(sid, targets, slot)
        if sp.get("special") == "power_word":
            return self.power_word(sid, targets[0], stats)
        dmg = sp.get("damage_at_slot_level") or sp.get("damage_at_character_level")
        if n > 1 and len(targets) == 1:
            if dmg:
                targets = targets * n  # rays/darts/beams all at the chosen foe
            else:
                targets += [f for f in sorted(self.foes(), key=lambda f: cb["dist"][f]) if f not in targets][: n - 1]
        for t in targets:
            if self.combat and self.chars[t]["alive"]:
                self.hit_target(t, sid, slot, *stats)
        if sp.get("repeat") and self.combat:
            self.add_effect("player", sid, repeat_targets=sorted(set(targets)), slot=slot)
        return True

    def hit_target(self, cid, sid, slot, m, dc, atk):
        sp = self.spells[sid]
        t = self.chars[cid]
        if sp.get("attack"):
            melee = sp["attack"] == "melee" or self.combat["dist"].get(cid, 99) <= 5
            adv = self.attack_adv(cid, melee)
            if sp["attack"] == "ranged" and any(self.combat["dist"][f] <= 5 for f in self.foes()):
                adv -= 1  # ranged spell attack with an enemy next to you
            nat, txt = d20(max(-1, min(1, adv)))
            b, btxt = self.roll_bonus(self.player, "attack_dice")
            total, ac = nat + atk + b, self.ac_mods(t, t["ac"], False)
            if not (nat == 20 or (nat != 1 and total >= ac)):
                self.say(f"  {sp['name']} vs {t['name']}: {txt}{atk:+d}{btxt}={total} vs AC {ac} - miss.", "combat")
                return
            crit = nat == 20 or (self.conds(t) & {"paralyzed", "unconscious"} and self.combat["dist"].get(cid, 99) <= 5)
            self.say(f"  {sp['name']} vs {t['name']}: {txt}{atk:+d}{btxt}={total} vs AC {ac} - {'CRITICAL ' if crit else ''}hit!", "good")
            self.spell_effect(cid, sid, slot, m, dc, crit=crit, extra=True)
        elif sp.get("save"):
            self.spell_damage(cid, sp, slot, m, dc, atk, sid=sid)
        else:
            self.spell_effect(cid, sid, slot, m, dc)

    def save_roll(self, cid, abil):
        t = self.chars[cid]
        if abil in ("str", "dex") and self.conds(t) & {"paralyzed", "stunned", "unconscious", "petrified"}:
            return 0, "auto-fail"
        nat, txt = d20(-1 if abil == "dex" and "restrained" in self.conds(t) else 0)
        return nat + mod(t["abilities"].get(abil, 10)), txt

    def spell_damage(self, cid, sp, slot, m, dc, atk=None, sid=None, label=None):
        """Saving-throw damage (and its condition on a failed save). `sp` may be an aura spec merged over its spell."""
        t = self.chars[cid]
        abil = sp.get("save")
        name = label or sp["name"]
        failed = True
        if abil:
            sv, txt = self.save_roll(cid, abil)
            failed = sv < dc
            self.say(f"  {name}: {t['name']} {abil.upper()} save {txt}={sv} vs DC {dc} - {'failed' if failed else 'saved'}.",
                     "good" if failed else "combat")
        expr = self.dice(sp, "damage_at_slot_level", slot) or self.dice(sp, "damage_at_character_level", slot)
        if expr:
            n, txt = roll(with_mod(expr, m))
            if not failed:
                n = n // 2 if sp.get("on_save") == "half" else 0
            if self.vulnerable(cid, sp.get("damage_type", "")):
                n *= 2
            if n:
                self.say(f"  {t['name']} takes {n} {sp.get('damage_type', '')} damage ({txt}).", "good")
                self.hurt(cid, n)
        if failed and sid and t["alive"]:
            self.apply_cond(cid, sid, dc)

    def spell_effect(self, cid, sid, slot, m, dc, crit=False, extra=False):
        """A hit or an unavoidable effect: damage, then condition/debuff."""
        sp, t = self.spells[sid], self.chars[cid]
        expr = self.dice(sp, "damage_at_slot_level", slot) or self.dice(sp, "damage_at_character_level", slot)
        if expr:
            e = with_mod(expr, m) + (self.extra_damage(cid) if extra else "")
            n, txt = roll(double_dice(e) if crit else e)
            if self.vulnerable(cid, sp.get("damage_type", "")):
                n *= 2
            self.say(f"  {t['name']} takes {max(0, n)} {sp.get('damage_type', '')} damage ({txt}).", "good")
            self.hurt(cid, max(0, n))
        if t["alive"]:
            self.apply_cond(cid, sid, dc)

    def apply_cond(self, cid, sid, dc):
        sp, t = self.spells[sid], self.chars[cid]
        if sp.get("condition"):
            self.add_effect(cid, sid, condition=sp["condition"], save=sp.get("save"), dc=dc, repeat_save=bool(sp.get("repeat_save")))
            self.say(f"  {t['name']} is {sp['condition']}!", "good")
        if sp.get("debuff"):
            self.add_effect(cid, sid, debuff=sp["debuff"])
            self.say(f"  {t['name']} is afflicted by {sp['name']}.", "good")

    def sleep_pool(self, sid, targets, slot):
        sp = self.spells[sid]
        pool, txt = roll(self.dice(sp, "damage_at_slot_level", slot) or "5d8")
        cond = sp.get("condition", "unconscious")
        self.say(f"  {pool} hit points of creatures are affected ({txt}).", "dim")
        for cid in sorted(set(targets), key=lambda c: self.chars[c]["hp"]):
            t = self.chars[cid]
            if t["hp"] > pool:
                break
            pool -= t["hp"]
            self.add_effect(cid, sid, condition=cond)
            self.say(f"  {t['name']} is {cond}!", "good")
        return True

    def power_word(self, sid, cid, stats):
        sp, t = self.spells[sid], self.chars[cid]
        cap = sp.get("hp_threshold", 100)
        if t["hp"] > cap:
            self.say(f"  {t['name']} has more than {cap} HP - the word has no power over it.", "combat")
        elif "kill" in sid:
            self.say(f"  {t['name']} dies instantly.", "good")
            self.hurt(cid, t["hp"])
        else:
            self.add_effect(cid, sid, condition=sp.get("condition", "stunned"), save=sp.get("save", "con"), dc=stats[1],
                            repeat_save=bool(sp.get("repeat_save", True)))
            self.say(f"  {t['name']} is {sp.get('condition', 'stunned')}!", "good")
        return True

    def charm_social(self, sid, rest, stats):
        sp = self.spells[sid]
        cid, _ = self.match_char(rest, self.here(True)) if rest else (None, "")
        if not cid:
            self.say(f"Cast {sp['name']} on whom? " + ", ".join(self.chars[c]["name"] for c in self.here(True)), "err")
            return False
        t = self.chars[cid]
        if "person" in sid and t["kind"] == "monster":
            self.say(f"{sp['name']} has no hold on {t['name']} - it is no person.", "combat")
            return True
        self.start_conc(sid)
        nat, txt = d20(1 if t["attitude"] < 0 else 0)  # 5e: advantage on the save if you're fighting/hostile
        abil = sp.get("save", "wis")
        sv = nat + mod(t["abilities"].get(abil, 10))
        self.say(f"You cast {sp['name']} on {t['name']}: {abil.upper()} save {txt}={sv} vs DC {stats[1]}.", "dim")
        if sv >= stats[1]:
            self.say(f"{t['name']} shakes off the magic" + (" - and knows you tried." if sp["level"] else "."), "combat")
            if sp["level"]:
                t["attitude"] = max(-100, t["attitude"] - 15)
            return True
        self.add_effect(cid, sid, condition="charmed", prev_attitude=t["attitude"])
        t["attitude"] = max(t["attitude"], 75)
        self.add_memory(cid, "characters", "player", f"{self.player['name']} seems a dear and trusted friend to me right now. (I am under {sp['name']}.)")
        self.say(f"{t['name']} is charmed - they regard you as a trusted friend ({self.dur_text(sp)}).", "good")
        return True

    # ---------- special handlers ----------
    def nearby(self, feet):
        """Locations within `feet` along exits: {lid: (feet, first exit name)}."""
        seen, todo = {self.loc_id(): (0, None)}, [self.loc_id()]
        while todo:
            a = todo.pop(0)
            for name, ex in self.locs[a]["exits"].items():
                d = seen[a][0] + ex["miles"] * 5280
                if d <= feet and (ex["to"] not in seen or d < seen[ex["to"]][0]):
                    seen[ex["to"]] = (d, seen[a][1] or name)
                    todo.append(ex["to"])
        return seen

    def spell_target_text(self, rest):
        words = [w for w in norm(rest).split()]
        while words and words[0] in FILLER:
            words.pop(0)
        return " ".join(words)

    def sp_locate_object(self, sid, rest, slot):
        sp, want = self.spells[sid], self.spell_target_text(rest)
        if not want:
            self.say("Locate what? e.g. /cast locate object ioun stones", "err")
            return False
        self.start_conc(sid)
        reach = sp.get("range") or 1000
        if reach < 100:
            reach = 1000
        self.say(f"You cast {sp['name']}, holding the image of '{want}' in your mind...", "good")
        hits = []
        for lid, (feet, ex) in self.nearby(reach).items():
            loc = self.locs[lid]
            places = [(e["id"], "on the ground") for e in loc["items"]] + \
                     [(e["id"], "hidden somewhere") for e in (loc.get("hidden") or {}).get("items", []) if not loc["hidden"].get("found")] + \
                     [(e["id"], f"carried by {self.chars[c]['name']}") for c in loc.get("characters", self.here(True) if lid == self.loc_id() else [])
                      if c in self.chars and c != "player" for e in self.chars[c].get("inventory", [])]
            for iid, how in places:
                if want in norm(self.item_name(iid)) or want in norm(iid):
                    hits.append((feet, lid, ex, iid, how))
        if not hits:
            cid, _ = self.match_char(want, list(self.chars))
            self.say(f"{self.chars[cid]['name']} is a creature - this spell finds only objects." if cid else
                     f"You sense nothing like that within {reach:,} feet.", "narr")
            return True
        feet, lid, ex, iid, how = min(hits)
        if lid == self.loc_id():
            self.say(f"The pull is right here: {self.item_name(iid)}, {how}." + (" (/search)" if how.startswith("hidden") else ""), "narr")
        else:
            self.say(f"You feel a tug toward the {ex} exit: {self.item_name(iid)} is about {round(feet):,} ft away, {how}, "
                     f"at {self.locs[lid]['name']}.", "narr")
        return True

    def sp_locate_creature(self, sid, rest, slot):
        sp, want = self.spells[sid], self.spell_target_text(rest)
        cid, _ = self.match_char(want, [c for c in self.chars if c != "player"]) if want else (None, "")
        if not cid:
            self.say("Locate whom? Name a creature you have seen.", "err")
            return False
        self.start_conc(sid)
        near = self.nearby(1000)
        c = self.chars[cid]
        self.say(f"You cast {sp['name']}...", "good")
        if c.get("location") in near and c["alive"]:
            feet, ex = near[c["location"]]
            self.say(f"{c['name']} is right here." if not feet else
                     f"You feel {c['name']} toward the {ex} exit, about {round(feet):,} ft away, at {self.locs[c['location']]['name']}.", "narr")
        else:
            self.say(f"You sense no trace of {c['name']} within 1,000 feet.", "narr")
        return True

    def is_magic(self, iid):
        it = self.items.get(iid, {})
        return it.get("magic") or it.get("type") in ("potion", "scroll") or it.get("spell")

    def sp_detect_magic(self, sid, rest, slot):
        self.start_conc(sid)
        loc = self.loc()
        found = [f"{self.item_name(e['id'])} (on the ground)" for e in loc["items"] if self.is_magic(e["id"])]
        found += [f"{self.item_name(e['id'])} ({'yours' if c == 'player' else self.chars[c]['name']})"
                  for c in ["player"] + self.here() for e in self.chars[c]["inventory"] if self.is_magic(e["id"])]
        found += [f"{self.chars[c]['name']} ({e['name']})" for c in self.here() for e in self.chars[c].get("effects", [])]
        h = loc.get("hidden") or {}
        hidden = not h.get("found") and any(self.is_magic(e["id"]) for e in h.get("items", []))
        self.say(f"You cast {self.spells[sid]['name']}. " + ("Auras glow: " + "; ".join(found) + "." if found else "You sense no magic in plain sight.")
                 + (" Something magical is hidden nearby. (/search)" if hidden else ""), "narr")
        return True

    def sp_identify(self, sid, rest, slot):
        want = self.spell_target_text(rest)
        e = self.match_item(want, self.player["inventory"] + self.loc()["items"]) if want else None
        if not e:
            self.say("Identify what? Name an item you carry or that lies here.", "err")
            return False
        it = self.items.get(e["id"], {})
        bits = [it.get("desc", "")] + [f"{k}: {it[k]}" for k in ("damage", "heal", "ac") if it.get(k)]
        bits += [f"Enchantment: {self.seed['item_effects'][x]['name']} - {self.seed['item_effects'][x]['desc']}" for x in it.get("effects", [])
                 if self.seed["item_effects"][x]["kind"] != "curse"]  # 5e: identify doesn't reveal curses
        if it.get("spell"):
            bits.append(f"It holds the spell {self.spells[it['spell']]['name']}: {self.spells[it['spell']].get('short', '')}")
        self.say(f"You cast {self.spells[sid]['name']} on the {it.get('name', e['id'])}: " + " ".join(b for b in bits if b)
                 + ("" if self.is_magic(e["id"]) else " It is not magical."), "narr")
        return True

    def sp_teleport(self, sid, rest, slot):
        want = self.spell_target_text(rest)
        if self.combat:
            self.say("You need calm to fix a destination - not in a fight. (Try a blink spell like Misty Step.)", "err")
            return False
        lid = next((k for k, l in self.locs.items() if want and (want == norm(l["name"]) or want in norm(l["name"]) or want == norm(k))), None)
        if not lid:
            self.say("Teleport where? Name a place in the vale, e.g. /cast teleport harrowgate square", "err")
            return False
        self.say(f"You cast {self.spells[sid]['name']}. The world folds - and you stand in {self.locs[lid]['name']}.", "good")
        self.talking = None
        self.move("player", lid)  # followers come along, as with travel
        self.cmd_look()
        return True

    def sp_blink(self, sid, rest, slot):
        sp = self.spells[sid]
        if not self.combat:
            self.say(f"You cast {sp['name']} and vanish, reappearing a short way off.", "narr")
            return True
        step = max(15, sp.get("range") or 30)
        for f in self.foes():
            self.combat["dist"][f] += step
        self.say(f"You cast {sp['name']} and reappear {step} ft further from your foes.", "good")
        return True

    def sp_revive(self, sid, rest, slot):
        sp = self.spells[sid]
        dead = [c for c in self.here(False) if not self.chars[c]["alive"] and not self.chars[c].get("summon")]
        cid, _ = self.match_char(rest, dead) if rest and dead else ((dead[0], "") if len(dead) == 1 else (None, ""))
        if not cid:
            self.say("Revive whom? " + (", ".join(self.chars[c]["name"] for c in dead) if dead else "No one lies dead here."), "err")
            return False
        t, lv = self.chars[cid], sp["level"]
        since = self.state["clock"] - t.get("died_at", self.state["clock"])
        if lv <= 3 and since > 1:
            self.say(f"{t['name']} has been dead too long for {sp['name']} (more than a minute).", "err")
            return False
        if lv <= 5 and since > 14400:
            self.say(f"{t['name']} has been dead more than ten days.", "err")
            return False
        cost = GIFT_COST.get(lv, 300)
        if self.gold(self.player) < cost:
            self.say(f"{sp['name']} needs diamonds worth {cost} gp, consumed by the spell. You have {self.gold(self.player)} gp.", "err")
            return False
        self.remove_item(self.player, "gold", cost)
        t["alive"], t["hp"] = True, t["max_hp"] if lv >= 7 else 1
        t["attitude"] = max(t["attitude"], 50)
        self.add_memory(cid, "characters", "player", f"{self.player['name']} brought me back from death with {sp['name']}.")
        self.say(f"You spend {cost} gp of diamonds. {t['name']} gasps back to life! ({t['hp']} HP)", "good")
        return True

    def sp_cure(self, sid, rest, slot):
        cid, _ = self.match_char(rest, self.here(True)) if rest else (None, "")
        cid = cid or "player"
        t = self.chars[cid]
        bad = [e for e in t.get("effects", []) if e.get("condition") or e.get("debuff")] if cid == "player" or t.get("following") \
            else [e for e in t.get("effects", []) if e.get("buff")]
        for e in bad:
            self.end_effect(cid, e, "is dispelled")
        if cid == "player" and sid in ("remove_curse", "greater_restoration", "wish"):
            cursed = sorted({m["item"] for m in self.item_mods(t) if m["kind"] == "curse"})
            t["uncursed"] = sorted(set(t.get("uncursed", [])) | set(cursed))
            bad = bad or cursed
            for iid in cursed:
                self.say(f"The curse on the {self.item_name(iid)} breaks - you can set it down now.", "good")
        if t.get("summon"):
            self.unsummon(cid)
        self.say(f"You cast {self.spells[sid]['name']}" + (f" on {t['name']}" if cid != "player" else "") + "."
                 + ("" if bad else " There is nothing for it to undo."), "good")
        return True

    def sp_speak_dead(self, sid, rest, slot):
        dead = [c for c in self.here(False) if not self.chars[c]["alive"] and self.chars[c]["talkable"] and not self.chars[c].get("summon")]
        cid, _ = self.match_char(rest, dead) if rest and dead else ((dead[0], "") if len(dead) == 1 else (None, ""))
        if not cid:
            self.say("Speak with which corpse? " + (", ".join(self.chars[c]["name"] for c in dead) if dead else "There are no talkable dead here."), "err")
            return False
        self.state.setdefault("speak_dead", {})[cid] = self.state["clock"] + 10
        self.add_memory(cid, "characters", "player", f"I am dead. {self.player['name']}'s spell lets my corpse answer a few questions, briefly and in a hollow voice.")
        self.say(f"{self.chars[cid]['name']}'s jaw creaks open. You have 10 minutes. (/talk {self.chars[cid]['name'].split()[0].lower()})", "good")
        return True

    def sp_food(self, sid, rest, slot):
        if "goodberry" in sid and "goodberry" in self.items:
            self.add_item(self.player, "goodberry", 10)
            self.say("Ten glowing berries fill your palm. Each heals 1 HP. (/use goodberry)", "good")
        else:
            self.dm_narrate(sid, rest)
        return True

    def sp_light(self, sid, rest, slot):
        self.dm_narrate(sid, rest)
        return True

    def sp_dm(self, sid, rest, slot):
        self.start_conc(sid)
        self.dm_narrate(sid, rest, roll_it=True)
        return True

    def dm_narrate(self, sid, rest, roll_it=False):
        """Utility magic: the dice set how well it goes, the DM (LLM) describes it; fixed text offline."""
        sp = self.spells[sid]
        nat = d20()[0] if roll_it else 10
        degree = ("works, but with an unwelcome complication" if nat == 1 else "works, but only just" if nat < 10
                  else "works exactly as described" if nat < 20 else "works brilliantly, beyond expectation")
        if roll_it:
            self.say(f"You cast {sp['name']}. (d20 = {nat}: it {degree})", "dim")
        if self.llm:
            loc = self.loc()
            try:
                r = self.llm.structured(
                    "You are the Dungeon Master of a D&D 5e game. Narrate the effect of a spell the player just cast in 2-3 vivid "
                    "sentences, true to the spell's rules. You must NOT give items or gold, move anyone, hurt or kill anyone, or reveal "
                    "secrets that the spell could not reveal. Write the shorthand code after every name: (CODE) characters, [CODE] "
                    "places, {CODE} objects; only codes listed here.\n" + self.code_lists(),
                    [{"role": "user", "content": f"Place: {self.token('locs', self.loc_id())} {loc['name']}. {loc['description']}\nPresent: "
                      f"{', '.join(self.token('chars', c) + ' ' + self.chars[c]['name'] for c in self.here(True)) or 'nobody'}\n"
                      f"Spell: {sp['name']} - {sp.get('desc', '')[:1200]}\n{self.facts(rest or '')}\n"
                      f"Player's intent: {rest or '(none given)'}\nOutcome roll: the spell {degree}."}], "narration", 400)
                txt = self.clean_tokens(r.get("text", "")).strip()
                self.note_refs(None, self.refs_in(txt))
                self.say(txt, "narr")
                return
            except Exception as e:
                self.say(f"(LLM error: {e})", "err")
        self.say(sp.get("narrate") or sp.get("short") or f"The magic of {sp['name']} takes hold.", "narr")

    # ---------- scrolls ----------
    def use_scroll(self, iid, rest):
        """5e spell scroll: on your class list to use; above your level, a check (DC 10 + level) or it is wasted."""
        p, it = self.player, self.items[iid]
        sid = it["spell"]
        sp = self.spells[sid]
        if p["class_id"] not in sp["classes"]:
            self.say(f"The words on the scroll swim before your eyes: {sp['name']} is not on the {p['class']} spell list.", "err")
            return
        if sp["level"] > self.max_spell_level():
            m = mod(p["abilities"][p["cast_ability"]]) if p.get("cast_ability") else 0
            nat, txt = d20()
            dc = 10 + sp["level"]
            self.say(f"The spell is beyond you: {(p.get('cast_ability') or 'int').upper()} check {txt}{m:+d}={nat + m} vs DC {dc}.", "dim")
            if nat + m < dc:
                self.remove_item(p, iid)
                self.say("The words slip away and the scroll crumbles to dust, wasted.", "err")
                if self.combat:
                    self.end_player_turn()
                return
        before = self.combat and self.combat.get("turn")
        if self.cast(sid, rest, scroll=iid):
            if any(e["id"] == iid for e in p["inventory"]):
                self.remove_item(p, iid)
            self.say(f"The {it['name']} crumbles to dust as its magic is spent.", "dim")
        return before
