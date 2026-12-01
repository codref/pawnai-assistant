# Pawn Assistant: install, run, test, build. The recorder (pawnai_recorder/) runs inside `serve`.
#
#   make setup            # everything: venv (assistant + recorder), HUD + desktop deps, HUD build
#   make up               # assistant (with the recorder) + desktop shell together (Ctrl+C stops all)
#   make build-all        # HUD, wheel/sdist and the desktop AppImage
#   make check-all        # every test suite
#
#   make run              # just the assistant: wake loop + HUD on http://127.0.0.1:$(PORT)/
#   make run DEVICE=3 ARGS="--debug-audio ./debug-audio"
#
# Variables (override on the command line):
#   CONFIG   YAML config; empty = discovery (./pawn-assistant.yaml, then ~/.config/...)
#   DEVICE   mic index or name for run/monitor; empty = config value
#   PORT     HUD port for run/open; empty = config value (8787 by default)
#   EXTRAS   pyproject extras installed by `make install`
#   ARGS     extra flags passed to `pawn-assistant serve`
#   WITH_DESKTOP=0   leave the desktop shell out of `make up`

UV      ?= uv
PA      := $(UV) run pawn-assistant
CONFIG  ?= $(if $(wildcard pawn-assistant.yaml),pawn-assistant.yaml,)
DEVICE  ?=
PORT    ?=
EXTRAS  ?= dev streaming wake-train
ARGS    ?=
SCHEMA  := contracts/hud-protocol.schema.json
NPM     ?= npm
UI_DIST := pawn_assistant/static/dist/index.html
UI_SRC  := $(shell find ui/src ui/index.html ui/vite.config.ts ui/package.json -type f 2>/dev/null)
WITH_DESKTOP    ?= 1
UNIT_DIR        := $(HOME)/.config/systemd/user
RECORDER_FROM   := ../pawnai-recorder/.pawnai-recorder.yml
FROM            ?= $(RECORDER_FROM)

CONFIG_FLAG := $(if $(CONFIG),--config $(CONFIG),)
DEVICE_FLAG := $(if $(DEVICE),--device $(DEVICE),)
PORT_FLAG   := $(if $(PORT),--port $(PORT),)
HUD_URL     := http://127.0.0.1:$(or $(PORT),8787)/

.DEFAULT_GOAL := help
.PHONY: help install config models devices probe monitor run run-debug open \
        test lint schema check build clean ui ui-dev ui-test ui-types \
        desktop desktop-sandbox desktop-test desktop-dist install-services uninstall-services \
        setup up build-all check-all recorder-import

help:
	@echo "Everything (assistant with the recorder inside + desktop)"
	@echo "  setup       install all: venv, ui/ + desktop/ deps, HUD build"
	@echo "  up          run the assistant + desktop shell, prefixed output, Ctrl+C stops all"
	@echo "              [WITH_DESKTOP=0 DEVICE= PORT= CONFIG=]"
	@echo "  build-all   HUD + wheel/sdist (dist/) + desktop AppImage (desktop/dist/)"
	@echo "  check-all   assistant (incl. recorder), ui and desktop test suites"
	@echo "Setup"
	@echo "  install     uv sync with extras: $(EXTRAS) (inexact: keeps torch / CPU llama wheel)"
	@echo "  config      copy pawn-assistant.example.yaml -> pawn-assistant.yaml (if missing)"
	@echo "  recorder-import  move an old recorder YAML into the config's recorder: section [FROM=$(RECORDER_FROM)]"
	@echo "  models      download Whisper, the intent LLM and the Piper voice"
	@echo "Audio"
	@echo "  devices     list input devices"
	@echo "  probe       pick a live mic (speak while it runs)"
	@echo "  monitor     live dB meter on DEVICE"
	@echo "Run"
	@echo "  run         serve wake loop + HUD ($(HUD_URL))  [DEVICE= PORT= CONFIG= ARGS=]"
	@echo "  run-debug   run, dumping wake/utterance WAVs into ./debug-audio"
	@echo "  open        open the HUD in the default browser"
	@echo "HUD (ui/, Vue 3 + Quasar)"
	@echo "  ui          build the HUD into pawn_assistant/static/dist (run/build do it when needed)"
	@echo "  ui-dev      Vite dev server on :5173 against a running serve (PAWN_URL=http://127.0.0.1:8787)"
	@echo "  ui-test     vitest"
	@echo "  ui-types    regenerate the protocol schema + TypeScript types"
	@echo "Desktop app (desktop/, Electron)"
	@echo "  desktop     run the tray shell against $(HUD_URL) (start \`make run\` or the service first)"
	@echo "  desktop-test  node --test for the shell"
	@echo "  desktop-dist  AppImage into desktop/dist/ (pacman: npm --prefix desktop run dist:pacman, needs libxcrypt-compat)"
	@echo "  install-services  write the systemd --user unit for the assistant (does not enable it)"
	@echo "Develop"
	@echo "  test        pytest"
	@echo "  lint        ruff check"
	@echo "  schema      regenerate $(SCHEMA) after changing server/protocol.py"
	@echo "  check       test + ui-test + desktop-test + lint"
	@echo "  build       HUD + wheel + sdist into dist/"
	@echo "  clean       remove build outputs and caches"

install:
	$(UV) sync --inexact $(addprefix --extra ,$(EXTRAS))

config:
	@if [ -e pawn-assistant.yaml ]; then \
		echo "pawn-assistant.yaml already exists, leaving it alone"; \
	else \
		cp pawn-assistant.example.yaml pawn-assistant.yaml && echo "wrote pawn-assistant.yaml"; \
	fi

recorder-import:
	$(PA) recorder-import $(FROM) $(CONFIG_FLAG)

models:
	$(PA) models pull $(CONFIG_FLAG)

devices:
	$(PA) list-devices

probe:
	$(PA) probe

monitor:
	$(PA) monitor $(DEVICE_FLAG)

run: $(UI_DIST)
	$(PA) serve $(CONFIG_FLAG) $(DEVICE_FLAG) $(PORT_FLAG) $(ARGS)

run-debug: $(UI_DIST)
	$(PA) serve $(CONFIG_FLAG) $(DEVICE_FLAG) $(PORT_FLAG) --debug-audio ./debug-audio $(ARGS)

open:
	xdg-open $(HUD_URL)

test:
	$(UV) run pytest -q

lint:
	$(UV) run ruff check pawn_assistant tests

schema:
	$(PA) protocol-schema -o $(SCHEMA)

ui/node_modules: ui/package.json
	$(NPM) --prefix ui install --no-audit --no-fund
	@touch ui/node_modules

$(UI_DIST): ui/node_modules $(UI_SRC)
	$(NPM) --prefix ui run build

ui: $(UI_DIST)

ui-dev: ui/node_modules
	$(NPM) --prefix ui run dev

ui-test: ui/node_modules
	$(NPM) --prefix ui test

ui-types: schema ui/node_modules
	$(NPM) --prefix ui run gen:types

desktop/node_modules: desktop/package.json
	$(NPM) --prefix desktop install --no-audit --no-fund
	@touch desktop/node_modules

# Chromium falls back to the SUID sandbox when unprivileged user namespaces
# are restricted (e.g. Ubuntu 24.04 AppArmor); the helper must be root:4755.
CHROME_SANDBOX := desktop/node_modules/electron/dist/chrome-sandbox

desktop-sandbox: desktop/node_modules
	@if [ -e $(CHROME_SANDBOX) ] && [ "$$(stat -c '%u %a' $(CHROME_SANDBOX))" != "0 4755" ]; then \
		echo "Fixing Electron chrome-sandbox permissions (needs sudo)"; \
		sudo chown root:root $(CHROME_SANDBOX) && sudo chmod 4755 $(CHROME_SANDBOX); \
	fi

desktop: desktop-sandbox
	cd desktop && ./node_modules/.bin/electron . --hud-url=$(HUD_URL)

desktop-test:
	cd desktop && node --test test/

desktop-dist: desktop/node_modules
	$(NPM) --prefix desktop run dist

install-services:
	@mkdir -p $(UNIT_DIR)
	sed -e 's|@REPO@|$(CURDIR)|g' -e 's|@CONFIG_FLAG@|$(if $(CONFIG),--config $(abspath $(CONFIG)),)|g' \
		packaging/pawn-assistant.service.in > $(UNIT_DIR)/pawn-assistant.service
	@if [ -e $(UNIT_DIR)/pawnai-recorder.service ]; then \
		echo "Removing the old pawnai-recorder unit (the assistant hosts the recorder now)"; \
		systemctl --user disable --now pawnai-recorder.service || true; \
		rm -f $(UNIT_DIR)/pawnai-recorder.service; \
	fi
	systemctl --user daemon-reload
	@echo "Installed. Start now:     systemctl --user start pawn-assistant"
	@echo "Start at login:           systemctl --user enable pawn-assistant"
	@echo "(or let the desktop app start them: Settings → Desktop → Services)"

uninstall-services:
	-systemctl --user disable --now pawn-assistant.service
	-systemctl --user disable --now pawnai-recorder.service 2>/dev/null
	rm -f $(UNIT_DIR)/pawn-assistant.service $(UNIT_DIR)/pawnai-recorder.service
	systemctl --user daemon-reload

check: test ui-test desktop-test lint

# ---------------------------------------------------------------- everything

setup: install ui/node_modules desktop/node_modules $(UI_DIST)
	@echo "Ready. Next: make config (if needed), make models, then make up"

up: $(UI_DIST) $(if $(filter 1,$(WITH_DESKTOP)),desktop/node_modules,)
	@PA="$(PA)" CONFIG_FLAG="$(CONFIG_FLAG)" DEVICE_FLAG="$(DEVICE_FLAG)" PORT="$(or $(PORT),8787)" ARGS="$(ARGS)" \
	WITH_DESKTOP="$(WITH_DESKTOP)" scripts/up.sh

build-all: build desktop-dist
	@echo "Built: dist/ (wheel + sdist with the HUD) and desktop/dist/ (AppImage)"

# Tests first, lint last (the repo still has style findings from before the HUD rewrite).
check-all: test ui-test desktop-test lint

build: ui
	$(UV) build

clean:
	rm -rf dist build *.egg-info .pytest_cache .ruff_cache pawn_assistant/static/dist
	find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +
