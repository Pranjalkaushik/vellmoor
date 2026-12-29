IMAGE := vellmoor
SAVES := $(CURDIR)/saves
# the real user even under `sudo make start` (sudo would otherwise make these root's)
ME := $(or $(SUDO_USER),$(USER))
MY_HOME := $(shell getent passwd $(ME) | cut -d: -f6)
MY_IDS := $(shell id -u $(ME)):$(shell id -g $(ME))
CONFIG := $(MY_HOME)/.config/vellmoor
PULSE := /run/user/$(shell id -u $(ME))/pulse/native
# /voice inside the container plays through the host's PulseAudio/PipeWire socket, when there is one
AUDIO := $(if $(wildcard $(PULSE)),-v $(PULSE):/run/pulse/native -e PULSE_SERVER=unix:/run/pulse/native)
# your Claude Code login, so the "Claude Code" provider works inside the container
CLAUDE := $(if $(wildcard $(MY_HOME)/.claude),-v $(MY_HOME)/.claude:/home/player/.claude) \
          $(if $(wildcard $(MY_HOME)/.claude.json),-v $(MY_HOME)/.claude.json:/home/player/.claude.json)

.PHONY: start build test

# make start: build the image and play. Saves go to ./saves (pick /saves/<name> in the game); LLM settings persist in
# ~/.config/vellmoor. API keys are passed through from your shell. Host networking lets Ollama / LM Studio on localhost work.
start: build
	mkdir -p $(SAVES) $(CONFIG)
	chown $(MY_IDS) $(SAVES) $(CONFIG)
	docker run --rm -it --network host --user $(MY_IDS) -e HOME=/home/player \
		-v $(SAVES):/saves -v $(CONFIG):/home/player/.config/vellmoor $(CLAUDE) $(AUDIO) \
		-e ANTHROPIC_API_KEY -e GEMINI_API_KEY -e OPENAI_API_KEY -e OPENROUTER_API_KEY \
		$(IMAGE)

build:
	docker build -t $(IMAGE) .

test: build
	docker run --rm $(IMAGE) python test_game.py
