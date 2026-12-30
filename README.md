# Vellmoor

A fantasy role-playing game that runs in your terminal. Create a character, pick a scenario, and explore a shared world of
towns, crypts and shrines. NPCs remember you, move around on their own, trade, give quests and fight back. An LLM of your choice
(Claude, Gemini, OpenAI, OpenRouter, Ollama, LM Studio...) voices the NPCs and narrates as Dungeon Master. You can also play
fully offline.

![In game](docs/screenshots/04-game.png)

## Install

Needs Linux (x86-64), Python 3.10+ and a 256-colour terminal at least 90x34 (smaller screens, down to 60x20, get a
compact layout).

```
sudo apt install pipx
pipx ensurepath          # then open a new terminal
pipx install git+https://github.com/Pranjalkaushik/vellmoor.git
```

### Android (Termux)

Play in landscape with a small font (pinch to zoom out) so the screen is at least 60x20. `python-pillow` draws the
pictures; without it the game runs but shows none. The first install compiles some parts and takes 15-30 minutes.

```
pkg install python git rust binutils python-pillow
pip install git+https://github.com/Pranjalkaushik/vellmoor.git
```

## Run

```
vellmoor
```

Update with `pipx upgrade vellmoor`. Uninstall with `pipx uninstall vellmoor`.

Optional: `sudo apt install espeak-ng` lets NPCs speak aloud with `/voice`.

## How to play

1. **Connect an LLM**: pick a provider, or "No LLM - play offline". API keys are read from `ANTHROPIC_API_KEY`,
   `GEMINI_API_KEY`, `OPENAI_API_KEY` or `OPENROUTER_API_KEY` if set. Settings are saved in `~/.config/vellmoor/`.
2. **New game**: name your world. It is saved under `~/.local/share/vellmoor/worlds/<name>` (type a full path to
   keep it somewhere else).
3. **Create your character**: name, race, one of 12 classes (Fighter, Wizard, Rogue, Cleric, Druid, Ranger, Barbarian,
   Paladin, Monk, Bard, Sorcerer, Warlock) and ability scores.

   ![Character creation](docs/screenshots/02-class-select.png)

4. **Choose a scenario**. All of them share one world:
   - **The Unpaid Tithe**: return the stolen tithe coffer to Sister Maren.
   - **Death House**: lured into a haunted row house in fog-bound Barovia; appease or defy the cult in the dungeon below.
   - **The Jade Toad**: take the idol from the Mirefolk shrine and bring it to Elder Fennick.
   - **Six Faces of Death**

   ![Scenario select](docs/screenshots/03-scenario.png)

5. **Play** by typing commands. Use arrow keys and number keys in menus, and `Tab` to complete commands.

| Command | What it does |
|---|---|
| `/help` | all commands |
| `/look`, `/map` | describe this place, open the map (Left/Right for other pages, such as building interiors; type a place's name or code to find it) |
| `/go <place>` | travel along a road |
| `/say <words>`, `/do <action>` | talk to NPCs, try anything |
| `/attack`, `/cast <spell>` | fight (every roll is a shown d20) |
| `/inventory`, `/sheet`, `/spells` | your gear, stats and spells |
| `/shop`, `/buy`, `/sell` | trade with shopkeepers |
| `Ctrl+Q` or `/quests` | quest tracker |
| `/save`, `/quit` | the game also saves after every command |

**Persuade or threaten.** Ask an NPC for something ("please come with me", "give me the key") and you roll Charisma
(Persuasion). Threaten them ("hand it over or else") and you roll Charisma (Intimidation) against their Insight, courage and
power. A threat works even on strangers, but it always makes them like you less, and fearless NPCs ignore it. If a roll fails,
you can't try that again on that NPC for 1-5 turns, longer the worse you missed.

![World map](docs/screenshots/06-map.png)

## Development

```
git clone https://github.com/Pranjalkaushik/vellmoor.git
cd vellmoor
pip install -r requirements.txt
python3 vellmoor.py      # play from source
python3 test_game.py     # self-checks
make start               # or play in Docker
```
