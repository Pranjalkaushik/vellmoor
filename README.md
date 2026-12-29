# Vellmoor — terminal RPG

Python 3.10+ standard library only (curses + urllib). No pip installs. Images use the bundled didder binary (Linux x86-64).

```
python3 vellmoor.py      # play
python3 dice.py 2d20kh1+5 4d6kh3   # dice roller script
python3 test_game.py     # self-checks
```

Setup runs in the same boxed TUI as the game (arrow keys / number keys + Enter). Pick an LLM (Claude Code, Claude, Gemini,
OpenAI, OpenRouter, Ollama, LM Studio, any OpenAI-compatible URL) or play offline, then continue or start a new game.
Character creation shows each of the 12 classes (Fighter, Wizard, Rogue, Cleric, Druid, Ranger, Barbarian, Paladin, Monk,
Bard, Sorcerer, Warlock) with its portrait (`classes` in `data/portraits.json`), stats, spells and gear.
API keys are read from `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` / `OPENAI_API_KEY` / `OPENROUTER_API_KEY` if set; settings go to `~/.config/vellmoor/config.json`.

## Files
- `data/seed.json` — the fixed world: locations, every character's sheet + starting memories, items, spells, the 3 scenarios, scenario locks.
- `data/portraits.json` — which image is the map, the DM, and each character's portrait. Shown with
  [didder](https://github.com/makew0rld/didder) (v1.3.0 release binary in `vendor/didder`, GPL-3): each image is resized and
  dithered onto the 256-colour terminal palette and drawn two pixels per cell with `▀`. Renders are cached in `.cache/img/`. No LLM involved.
- `engine.py` — rules, combat, dialogue, memory. `vellmoor.py` — setup menus + curses TUI. `llm.py` — HTTP connectors.

## Save folder (new game wipes and rebuilds only these)
```
save.json  world.json  world_start.json
characters/<id>/character.json
characters/<id>/memory/characters/<other_id>/seed_0001.md, play_0001.md ...
characters/<id>/memory/locations/<location_id>/...
```
`fixed` in each sheet (temperament, values: volatility/power/courage/greed/honesty/loyalty/trust) is never written by the game or the LLM.
`volatility` caps how far one conversation can move an NPC's attitude.
`world.json` is the live world: locations, `connections`, who is at each location, special objects there, and `objects`
(every quest/readable item with its fixed text and where it is now: `location:`, `character:` or `hidden:`). It updates on every save.
`world_start.json` is the same snapshot from the start of the run, never changed. Movement must follow `connections`, and on load
any `character.json` location that disagrees with `world.json` is put back.

NPC combat: humanoid NPCs have a fixed `combat_class` + `level` in their sheet; HP, AC (from armour they carry, or the
class's unarmored defense), weapon attacks and cantrips are calculated by the same rules as the player. Monsters keep stat blocks.
Every NPC attack, initiative and saving throw is a shown d20 roll; NPC save spells (e.g. Sacred Flame) make you roll the save.
Followers fight on your side and roll their own attacks (shortcut: enemies still only target you).

NPCs move too, always one connection at a time and taking game time (3 mph); travellers are listed in `on_the_road`.
In dialogue the LLM may add `[go:<location_id>]`, `[follow]`, `[stay]` or `[take:<item_id>]`; the game only obeys if the NPC's
attitude is at least 20 and it isn't bound or guarding something (`bound`, `blocks_exit`, `guarded_by` in `data/seed.json`).
Persuading an NPC (`[go]`, `[follow]`, `[give]`) needs a fixed relationship of `10 + (10 - trust) * 4` + its type's extra (`fixed.type`, table `npc_types` in `data/seed.json`: child +0 ... guard +60, monster never) (from the sheet's
`values.trust`) AND a Persuasion check: d20 + CHA (+ proficiency if the class has `persuasion`) vs DC `10 + (10-trust)/2 + power/2`,
easier the more they like you. A failed roll can't be retried for an hour of game time.

Quests: when an NPC asks for help the LLM adds `[quest:Title | ask | needs | rewards]`. The game keeps only needs it can check
(`give <item> to <char>`, `bring <item>`, `kill <char>`, `visit <location>`, `talk <char>`) and rewards of up to 100 gold and/or ordinary items
(never quest items). One open quest per NPC; you're paid when you return to them. `Ctrl+Q` (or `/quests`) opens the tracker,
with the scenario's main quest on top. Quests are saved in `save.json`.

Townsfolk: characters with `"generic": true` (Wick and Guardsman Brisk in the square, Hob at the Rusty Lantern, King Aldric,
Queen Corvina and Tobble the jester at Harrow Keep, Granny Wenna at the cemetery, the Grey Maid at Hollow House, Marta and
Grandfather Pike in Reedwater) are locals marked `[local - ask around]` in `/look`. They remember their place's past, so you can
ask around for information; they never give quests and are never part of one. Portraits: `character-images/NPC/`.

Shops and gifts: shopkeepers have a `shop` price list (gold) in `data/seed.json`; their stock is their inventory. `/shop` lists
wares, `/buy <item> [xN]` quotes the listed price and `/yes` (or `/no`) settles it. `/sell <item> [xN] [to name]` gets an offer from someone who doesn't dislike you: 60% of the item's value at neutral, up to full value as they warm to you; `/yes` to accept. `/give <n> gold` to an NPC is a payment: what they hand over with `[give]` is
charged at the list price, no persuasion roll. NPCs can also hand you anything they choose (`[give:<item or short name>]`); an
ordinary thing the item list lacks is created and saved with the game. Asking for something unpaid needs persuasion; quest
objects only come from what an NPC really holds. NPCs give gold with `[pay:N]` (at most what they have).

Fixed daily trips ("meets someone") are `schedule` entries in `data/seed.json` (Captain Varn, Oswin). They carry their inventory with them.

## Scenarios
1. **The Unpaid Tithe** (Harrowgate): return the stolen tithe coffer to Sister Maren.
2. **The Hollow Inheritance** (Greymist): break Lady Ysolde's heart-locket in the cellar shrine.
3. **The Jade Toad** (Reedwater): take the idol from the Mirefolk shrine and bring it to Elder Fennick.

All three share one world. The final step of each is locked in code to its own scenario (Maren only accepts the coffer
from the Guild agent, only Hollow blood breaks the locket, only the blessed reed lifts the Toad).

## Screen
Status bar · DM text + Dice (a d20 tumbles on every roll, then shows the result; CC0 animation in `assets/dice/`) · character portrait + dialogue · inventory grid (after `/inventory`, else previous prompts)
· left hand, right hand, belt 1-3 · action line. `Tab` completes commands, `D`+`↑/↓` scrolls the DM box (DM narration only), `N`+`↑/↓` the NPC dialogue; rules, rolls and errors go to the prompt log box. Needs at least 90x34.
Characters listed in `data/portraits.json` show their image; the rest are drawn once by the LLM and cached in `<save>/art/`.

Type `/help` in game for all commands (`/explain {code}` describes an item you carry, e.g. `/explain {PH}`).
