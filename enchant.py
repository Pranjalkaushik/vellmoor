"""Item effects: D&D 5e enchantments and curses on objects (seed["item_effects"], listed by id in an item's "effects").
An effect works while its item is carried, or only while equipped (in hand / worn), per the effect's "when".
At most 3 attunement items work at once. A cursed item can't be unequipped, dropped or given away until remove curse.
Mixed into engine.Game; buffs() in spells.py folds these in, so AC, resistances, speed, saves etc. need no extra code."""
import re

from dice import d20, roll

BERSERK_OK = {"attack", "approach", "end", "look", "sheet", "inventory", "help", "map", "roll", "focus", "who", "mission", "quests"}
PIERCE = re.compile(r"bite|fang|tusk|spear|arrow|bolt|bow|dagger|rapier|javelin|trident|pike|horn|sting|spike|chain|shortsword|crossbow|beak", re.I)
SLASH = re.compile(r"claw|sword|scimitar|axe|halberd|talon|blade|glaive|sickle|whip|scythe|cleaver", re.I)


class ItemEffects:
    def item_mods(self, ch):
        """Active item effects on a character: [{effect fields..., "id", "item"}]."""
        if ch.get("kind") != "player" and not ch.get("class_stats"):
            return []  # monsters' stat blocks already include their gear
        cat, eq = self.seed.get("item_effects", {}), ch.get("equipped")
        worn = {eq.get("main_hand"), eq.get("off_hand"), eq.get("armor")} if ch.get("kind") == "player" else None
        freed, out, attuned = set(ch.get("uncursed", [])), [], 0
        curse = lambda e: not any(cat.get(x, {}).get("kind") == "curse" for x in self.items.get(e["id"], {}).get("effects", []))
        for e in sorted(ch.get("inventory", []), key=curse):  # a curse claims its attunement slot first
            live = [cat[x] | {"id": x, "item": e["id"]} for x in self.items.get(e["id"], {}).get("effects", [])
                    if x in cat and (cat[x]["when"] == "carried" or worn is None or e["id"] in worn)]
            if e["id"] in freed:  # remove curse ends attunement: curse and attuned powers stop
                live = [f for f in live if not f["attune"] and f["kind"] != "curse"]
            if any(f["attune"] for f in live):
                if attuned >= 3:
                    continue
                attuned += 1
            out += live
        return out

    def has_mod(self, ch, key):
        return [m[key] for m in self.item_mods(ch) if m.get(key)]

    def weapon_mods(self, p):
        wid = p["equipped"]["main_hand"]
        return [m for m in self.item_mods(p) if m["item"] == wid and m["when"] == "equipped"]

    def bound(self, iid):
        """Refusal text if a curse holds this item to you, else None."""
        for m in self.item_mods(self.player):
            if m["item"] == iid and m["kind"] == "curse":
                return f"The {self.item_name(iid)} won't leave you - it is cursed ({m['name']}). Only remove curse can free you."
        return None

    def refresh_items(self):
        """Apply item effects that change the sheet itself (ability scores, max HP) and announce new ones."""
        p = self.player
        mods = self.item_mods(p)
        base = p.setdefault("true_abilities", dict(p["abilities"]))
        p["abilities"] = {a: max([v] + [m["set_ability"][a] for m in mods if a in m.get("set_ability", {})]) for a, v in base.items()}
        want = sum(m.get("hp_per_level", 0) for m in mods) * p["level"]
        delta = want - p.get("item_hp", 0)
        if delta:
            p["item_hp"], p["max_hp"] = want, p["max_hp"] + delta
            p["hp"] = max(min(p["hp"] + max(delta, 0), p["max_hp"]), min(p["hp"], 1))
        seen = set(p.get("felt_effects", []))
        for m in mods:
            key = f"{m['item']}:{m['id']}"
            if key not in seen:
                seen.add(key)
                if m["kind"] == "curse":
                    self.say(f"A chill grips you: the {self.item_name(m['item'])} is CURSED - {m['name']}. {m['desc']}", "err")
                else:
                    self.say(f"The {self.item_name(m['item'])} stirs with magic: {m['name']} - {m['desc']}", "good")
        p["felt_effects"] = sorted(seen)

    def can_heal(self, ch):
        if ch.get("kind") == "player" and self.has_mod(ch, "no_heal"):
            self.say("The rot in your flesh devours the healing.", "err")
            return False
        return True

    def attack_type(self, atk):
        name = atk.get("name", "")
        sp = next((s for s in self.spells.values() if s["name"] == name), None)
        if sp:
            return sp.get("damage_type")
        return "piercing" if PIERCE.search(name) else "slashing" if SLASH.search(name) else "bludgeoning"

    def save_bonus(self, ch, abil=None):
        """Flat bonus and advantage (-1 disadvantage) for one of the player's saving throws."""
        dis = abil and abil in self.has_mod(ch, "save_disadvantage")
        return sum(self.buffs(ch, "save")), -1 if dis else 0

    def torpor_check(self):
        """Curse of torpor: True if you lose this turn."""
        for t in self.has_mod(self.player, "torpor"):
            b, adv = self.save_bonus(self.player, t["save"])
            nat, txt = d20(adv)
            sv = nat + (self.player["abilities"][t["save"]] - 10) // 2 + b
            if sv < t["dc"]:
                self.say(f"The curse weighs on you (WIS save {txt}={sv} vs DC {t['dc']}) - you can't bring yourself to act this turn.", "err")
                return True
        return False

    def berserk_check(self):
        if not self.combat or self.combat.get("berserk"):
            return
        for b in self.has_mod(self.player, "berserk"):
            bonus, adv = self.save_bonus(self.player, b["save"])
            nat, txt = d20(adv)
            sv = nat + (self.player["abilities"][b["save"]] - 10) // 2 + bonus
            if sv < b["dc"]:
                self.combat["berserk"] = True
                self.say(f"Rage floods you (WIS save {txt}={sv} vs DC {b['dc']}) - you go BERSERK and must fight until no foe stands!", "err")
                return

    def regen_items(self, minutes_from, minutes_to):
        p = self.player
        blocks = min(48, minutes_to // 10 - minutes_from // 10)
        for d in self.has_mod(p, "regen_10min"):
            if blocks > 0 and p["hp"] < p["max_hp"] and self.can_heal(p):
                n = sum(roll(d)[0] for _ in range(blocks))
                p["hp"] = min(p["max_hp"], p["hp"] + n)
