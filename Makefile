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

REPO := git+https://github.com/Pranjalkaushik/vellmoor.git
VERSION := $(shell sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)

.PHONY: start build test release version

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

# make release: publish the version in pyproject.toml. pipx installs from GitHub, so a release is a pushed main + tag
# v<version>; then this machine's pipx copy is reinstalled from it. Bump pyproject's version first (the tag must be new).
release: test
	@test "$$(git branch --show-current)" = main || { echo "release from main"; exit 1; }
	@test -z "$$(git status --porcelain)" || { echo "commit or stash your changes first"; exit 1; }
	@! git rev-parse -q --verify "refs/tags/v$(VERSION)" >/dev/null || { echo "tag v$(VERSION) exists - bump version in pyproject.toml"; exit 1; }
	git tag -a "v$(VERSION)" -m "vellmoor $(VERSION)"
	git push origin main "v$(VERSION)"
	pipx install --force "$(REPO)"
	@$(MAKE) --no-print-directory version

# make version: the version in this checkout, on GitHub (origin/main) and in your pipx install
version:
	@git fetch -q origin main
	@local=$(VERSION); \
	 remote=$$(git show origin/main:pyproject.toml | sed -n 's/^version = "\(.*\)"/\1/p'); \
	 piped=$$(pipx list --short 2>/dev/null | awk '$$1 == "vellmoor" {print $$2}'); \
	 echo "checkout : $$local"; echo "github   : $$remote"; echo "pipx     : $${piped:-not installed}"; \
	 if [ "$$local" = "$$remote" ] && [ "$$remote" = "$$piped" ]; then echo "in sync"; \
	 else echo "OUT OF SYNC - make release (after bumping pyproject.toml) or pipx install --force $(REPO)"; fi
