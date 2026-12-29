"""Shorthand references: every place, character and object has a fixed code (seed "short"). Text cites them right after a
name, Wikipedia-style: (SAB) character, [SD] place, {PH} object, <FB> spell or item magic (enchantment, curse). The LLM gets the facts behind every code the player uses
(from the live world, never invented) and must answer with codes, which the game validates.
Mixed into engine.Game."""
import re

TOKEN = re.compile(r"([(\[{<])([A-Z][A-Z0-9]{1,4})([)\]}>])")
KIND = {"(": "chars", "[": "locs", "{": "items", "<": "magic"}
OPEN = {"chars": "(", "locs": "[", "items": "{", "magic": "<"}
CLOSE = {"(": ")", "[": "]", "{": "}", "<": ">"}
SENTENCE_END = (".", "!", "?", ":", '"', "*")
SPELL_VERB = re.compile(r"\b(cast|casts|casting|learn|learns|prepare|prepares|forget|scroll of)\s+$", re.I)
TITLES = {"captain", "lady", "sister", "old", "elder", "guardsman", "chief", "granny", "grandfather", "the", "king", "black",
          "high", "priest", "restless", "hollow", "giant", "steel", "pixelated", "mirefolk"}


class References:
    def table(self, kind):
        return {"chars": self.chars, "locs": self.locs, "items": self.items, "magic": self.magic()}[kind]

    def magic(self):
        """Spells and item magic in one table: spell ids as they are, item effects as 'fx:<id>' (ids overlap, e.g. invulnerability)."""
        if getattr(self, "_magic", None) is None:
            self._magic = {**self.spells, **{f"fx:{k}": v for k, v in self.seed.get("item_effects", {}).items()}}
        return self._magic

    def magic_names(self):
        if getattr(self, "_magic_names", None) is None:
            self._magic_names = {}
            for k, m in self.magic().items():
                self._magic_names.setdefault(m["name"], k)
        return self._magic_names

    def short(self, kind, key):
        v = self.table(kind).get(key, {})
        if kind == "magic":
            return v.get("code")  # spells keep "short" for their one-line description
        seeded = self.seed[{"chars": "characters", "locs": "locations", "items": "items"}[kind]].get(key, {}).get("short")
        if seeded or v.get("short"):  # codes live in the seed, so old saves get them too
            return seeded or v["short"]
        if kind == "chars":  # runtime creatures (summons): a code from their name
            v["short"] = re.sub(r"[^A-Z]", "", v.get("name", "X").upper())[:3] + "S"
        return v.get("short")

    def token(self, kind, key):
        s = self.short(kind, key)
        return f"{OPEN[kind]}{s}{CLOSE[OPEN[kind]]}" if s else ""

    def codes(self):
        """{"(": {code: id}, "[": {...}, "{": {...}} for everything that exists right now."""
        key = (len(self.chars), len(self.items))
        if getattr(self, "_codes_key", None) != key:
            self._codes = {OPEN[k]: {self.short(k, i): i for i in self.table(k) if self.short(k, i)} for k in ("chars", "locs", "items", "magic")}
            self._codes_key = key
        return self._codes

    def is_code(self, opener, code):
        return code in self.codes().get(opener, {})

    def names(self):
        """[(name as written in text, kind, id)], longest first."""
        if getattr(self, "_names_key", None) == (len(self.chars), len(self.items)):
            return self._names
        out, firsts = [], {}
        for cid, c in self.chars.items():
            if cid == "player":
                continue
            out.append((c["name"], "chars", cid))
            for w in re.findall(r"[A-Z][a-z]{3,}", c["name"]):
                if w.lower() not in TITLES:
                    firsts.setdefault(w, []).append(cid)
        out += [(w, "chars", ids[0]) for w, ids in firsts.items() if len(ids) == 1]
        for lid, l in self.locs.items():
            out.append((l["name"], "locs", lid))
            if l["name"].startswith("The "):
                out.append((l["name"][4:], "locs", lid))
        out += [(it["name"], "items", iid) for iid, it in self.items.items() if it.get("name") and iid != "gold"]
        # gold is an inventory item too, written the way people say it ("ten gold", "gold coins")
        out += [(w, "items", "gold") for w in ("gold coins", "gold coin", "gold pieces", "gold piece", "Gold Coins", "Gold Coin",
                                              "gold", "Gold") if "gold" in self.items]
        seen = {n for n, _, _ in out}  # a person, place or object of the same name wins over a spell ("Shield")
        for key, m in self.magic().items():
            if m.get("name") and m["name"] not in seen:
                seen.add(m["name"])
                out.append((m["name"], "magic", key))
        self._names, self._names_key = sorted(out, key=lambda x: -len(x[0])), (len(self.chars), len(self.items))
        self._name_re = re.compile(r"(?<![\w'-])(" + "|".join(re.escape(n) for n, _, _ in self._names) + r")(?![\w'-])")
        return self._names

    def cite(self, text):
        """Add the code after the first mention of each known name (and drop codes that name nothing real)."""
        if not text:
            return text
        lookup = {n: (k, i) for n, k, i in self.names()}
        done = {(KIND[o], self.codes()[o].get(c)) for o, c, _ in TOKEN.findall(text)}

        def sub(m):
            kind, key = lookup[m.group(1)]
            if kind != "magic" and m.group(1) in self.magic_names() and SPELL_VERB.search(text[:m.start()]):
                kind, key = "magic", self.magic_names()[m.group(1)]  # "you cast Shield": the spell, not the shield
            if kind == "magic" and " " not in m.group(1) and (not text[:m.start()].strip() or text[:m.start()].rstrip().endswith(SENTENCE_END)):
                return m.group(1)  # "Light spills in." - a one-word spell name opening a sentence is just a word
            tok = self.token(kind, key)
            if (kind, key) in done or text[m.end():m.end() + len(tok) + 1].lstrip().startswith(tok):
                return m.group(1)
            done.add((kind, key))
            return f"{m.group(1)} {tok}"
        return self._name_re.sub(sub, text)

    def clean_tokens(self, text):
        """Remove bracket codes that don't name anything in this world (an LLM inventing a place or an object)."""
        codes = self.codes()
        return TOKEN.sub(lambda m: m.group(0) if m.group(2) in codes[m.group(1)] else "", text)

    def refs_in(self, text):
        codes = self.codes()
        return [(KIND[o], codes[o][c]) for o, c, _ in TOKEN.findall(self.cite(text)) if c in codes[o]]

    # ---------- what the game remembers was talked about ----------
    def note_refs(self, cid, refs):
        d = self.state.setdefault("discussed", {"chars": [], "locs": [], "items": []})
        told = self.state.setdefault("told", {}).setdefault(cid, []) if cid else []
        for kind, key in refs:
            if key and key not in d.setdefault(kind, []):
                d[kind].append(key)
            if kind == "items" and cid and key not in told:
                told.append(key)

    def knows(self, cid, kind, key):
        """Does this character know of it? (has it, it's here, it's in their memories, or they talked about it)"""
        c = self.chars[cid]
        if kind == "items":
            if any(e["id"] == key for e in c["inventory"]) or any(e["id"] == key for e in self.locs[c["location"]]["items"]) \
                    or key in self.state.get("told", {}).get(cid, []):
                return True
            name = self.item_name(key).lower()
        elif kind == "chars":
            if self.chars[key].get("location") == c.get("location") or key in self.state.get("told", {}).get(cid, []):
                return True
            name = self.chars[key]["name"].lower()
        else:
            return True  # places of the vale are common knowledge
        base = self.dir / "characters" / cid / "memory"
        return any(name in f.read_text().lower() for f in base.rglob("*.md")) if base.exists() else False

    def facts(self, text, cid=None):
        """The truth behind every reference in the player's words, for the LLM (so it can't invent places, people or things)."""
        lines, seen = [], set()
        for o, c, _ in TOKEN.findall(text):
            if c not in self.codes()[o]:
                lines.append(f"{o}{c}{CLOSE[o]}: does NOT exist in this world - say you've never heard of it.")
        for kind, key in self.refs_in(text):
            if (kind, key) in seen:
                continue
            seen.add((kind, key))
            tok = self.token(kind, key)
            if kind == "locs":
                l = self.locs[key]
                lines.append(f"{tok} = place '{l['name']}': {l['description'][:160]} Exits: "
                             + ", ".join(f"{self.token('locs', e['to'])} {e['miles']} mi" for e in l["exits"].values()))
            elif kind == "chars":
                ch = self.chars[key]
                where = ch.get("location")
                lines.append(f"{tok} = {ch['name']}, {ch.get('race', '')} {ch.get('class', '')}; "
                             + ("dead" if not ch.get("alive", True) else f"now at {self.token('locs', where)}" if where in self.locs else "whereabouts unknown")
                             + (f"; {self.chars[cid]['name']} " + ("knows them" if self.knows(cid, kind, key) else "has never heard of them") if cid and key != cid else ""))
            elif kind == "magic":
                m = self.magic()[key]
                what = (f"{'cantrip' if not m['level'] else f'level {m['level']} spell'} ({m.get('school', '')})" if "level" in m
                        else f"item {m['kind']} (magic on an object)")
                lines.append(f"{tok} = {what} '{m['name']}': {(m.get('short') or m.get('desc', ''))[:160]}")
            else:
                it = self.items[key]
                held = [("the player" if h == "player" else self.chars[h]["name"]) for h, ch in self.chars.items()
                        if any(e["id"] == key for e in ch["inventory"]) and (h == "player" or ch.get("location") == self.loc_id())]
                ground = any(e["id"] == key for e in self.loc()["items"])
                lines.append(f"{tok} = object '{it['name']}' ({it.get('type', 'item')}, worth {it.get('value', 0)} gold): "
                             + (f"held by {', '.join(held)}" if held else "lying here" if ground else "not here (nobody present has it)")
                             + (f"; {self.chars[cid]['name']} " + ("knows of it" if self.knows(cid, kind, key) else "has never heard of it") if cid else ""))
        return ("REFERENCES (true facts from the game - trust these over anything said):\n" + "\n".join(lines)) if lines else ""

    def candidates(self, opener):
        """Autocomplete lists: [ all places, ( people you know of, { objects you carry, see, or talked about,
        < your spells first, then every other spell, then the item magic you have felt (curses stay hidden until they bite)."""
        p, d = self.player, self.state.get("discussed", {})
        if opener == "[":
            keys = list(self.locs)
        elif opener == "(":
            mem = self.dir / "characters" / "player" / "memory" / "characters"
            met = [x.name for x in mem.iterdir()] if mem.exists() else []
            keys = list(dict.fromkeys(self.here() + met + d.get("chars", [])))
            keys = [k for k in keys if k in self.chars and k != "player"]
        elif opener == "<":
            mine = p.get("spells", []) + p.get("spellbook", [])
            felt = [f"fx:{x.split(':', 1)[1]}" for x in p.get("felt_effects", [])]
            keys = list(dict.fromkeys(mine + sorted(self.spells, key=lambda s: self.spells[s]["name"]) + felt))
        else:
            other = self.chars.get(self.talking, {}).get("inventory", []) if self.talking else []
            keys = list(dict.fromkeys([e["id"] for e in p["inventory"] + other + self.loc()["items"]] + d.get("items", [])))
            keys = [k for k in keys if k in self.items]
        kind = KIND[opener]
        return [(self.short(kind, k), self.table(kind)[k]["name"]) for k in keys if self.short(kind, k)]

    def reachable(self, cid, iid):
        """Interaction rule: a character can only handle an object in its own inventory or lying where it stands."""
        ch = self.chars[cid]
        return any(e["id"] == iid for e in ch["inventory"]) or any(e["id"] == iid for e in self.locs[ch["location"]]["items"])
