# Pawn Assistant: install, run, test, build. Also drives ../pawnai-recorder and desktop/.
#
#   make setup            # everything: assistant venv, recorder venv, HUD + desktop deps, HUD build
#   make up               # recorder + assistant + desktop shell together (Ctrl+C stops all)
#   make build-all        # HUD, wheel/sdist and the desktop AppImage
#   make check-all        # every test suite, both repos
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
#   RECORDER_DIR / RECORDER_CONFIG / RECORDER_PORT   the recorder checkout, its YAML, its port
#   WITH_RECORDER=0 / WITH_DESKTOP=0                 leave a part out of `make up`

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
RECORDER_DIR    ?= $(abspath ../pawnai-recorder)
RECORDER_CONFIG ?= $(RECORDER_DIR)/.pawnai-recorder.yml
RECORDER_PORT   ?= 8765
RECORDER_PY     := $(RECORDER_DIR)/.venv/bin/python
WITH_RECORDER   ?= 1
WITH_DESKTOP    ?= 1
UNIT_DIR        := $(HOME)/.config/systemd/user

CONFIG_FLAG := $(if $(CONFIG),--config $(CONFIG),)
DEVICE_FLAG := $(if $(DEVICE),--device $(DEVICE),)
PORT_FLAG   := $(if $(PORT),--port $(PORT),)
HUD_URL     := http://127.0.0.1:$(or $(PORT),8787)/

.DEFAULT_GOAL := help
.PHONY: help install config models devices probe monitor run run-debug open \
        test lint schema check build clean ui ui-dev ui-test ui-types \
        desktop desktop-test desktop-dist install-services uninstall-services \
        setup up build-all check-all recorder recorder-install recorder-test

help:
	@echo "Everything (assistant + recorder + desktop)"
	@echo "  setup       install all: assistant venv, recorder venv ($(RECORDER_DIR)), ui/ + desktop/ deps, HUD build"
	@echo "  up          run recorder + assistant + desktop shell, prefixed output, Ctrl+C stops all"
	@echo "              [WITH_RECORDER=0 WITH_DESKTOP=0 DEVICE= PORT= CONFIG= RECORDER_CONFIG=]"
	@echo "  build-all   HUD + wheel/sdist (dist/) + desktop AppImage (desktop/dist/)"
	@echo "  check-all   assistant, ui, desktop and recorder test suites"
	@echo "Setup"
	@echo "  install     uv sync with extras: $(EXTRAS) (inexact: keeps torch / CPU llama wheel)"
	@echo "  config      copy pawn-assistant.example.yaml -> pawn-assistant.yaml (if missing)"
	@echo "  models      download Whisper, the intent LLM and the Piper voice"
	@echo "Audio"
	@echo "  devices     list input devices"
	@echo "  probe       pick a live mic (speak while it runs)"
	@echo "  monitor     live dB meter on DEVICE"
	@echo "Run"
	@echo "  run         serve wake loop + HUD ($(HUD_URL))  [DEVICE= PORT= CONFIG= ARGS=]"
	@echo "  recorder    run pawnai-recorder serve on 127.0.0.1:$(RECORDER_PORT) with $(RECORDER_CONFIG)"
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
	@echo "  install-services  write systemd --user units for the assistant + recorder (does not enable them)"
	@echo "                    [RECORDER_DIR=$(RECORDER_DIR) RECORDER_CONFIG=...]"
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

desktop: desktop/node_modules
	cd desktop && ./node_modules/.bin/electron . --hud-url=$(HUD_URL)

desktop-test:
	cd desktop && node --test test/

desktop-dist: desktop/node_modules
	$(NPM) --prefix desktop run dist

install-services:
	@mkdir -p $(UNIT_DIR)
	sed -e 's|@REPO@|$(CURDIR)|g' -e 's|@CONFIG_FLAG@|$(if $(CONFIG),--config $(abspath $(CONFIG)),)|g' \
		packaging/pawn-assistant.service.in > $(UNIT_DIR)/pawn-assistant.service
	sed -e 's|@RECORDER@|$(RECORDER_DIR)|g' -e 's|@RECORDER_CONFIG@|$(RECORDER_CONFIG)|g' \
		packaging/pawnai-recorder.service.in > $(UNIT_DIR)/pawnai-recorder.service
	systemctl --user daemon-reload
	@echo "Installed. Start now:     systemctl --user start pawn-assistant pawnai-recorder"
	@echo "Start at login:           systemctl --user enable pawn-assistant pawnai-recorder"
	@echo "(or let the desktop app start them: Settings → Desktop → Services)"

uninstall-services:
	-systemctl --user disable --now pawn-assistant.service pawnai-recorder.service
	rm -f $(UNIT_DIR)/pawn-assistant.service $(UNIT_DIR)/pawnai-recorder.service
	systemctl --user daemon-reload

check: test ui-test desktop-test lint

# ---------------------------------------------------------------- everything

$(RECORDER_PY):
	$(UV) venv $(RECORDER_DIR)/.venv

recorder-install: $(RECORDER_PY)
	$(UV) pip install --python $(RECORDER_PY) -e $(RECORDER_DIR)/pawn_queue -e "$(RECORDER_DIR)[dev]"

recorder: $(RECORDER_PY)
	cd $(RECORDER_DIR) && $(RECORDER_PY) -m pawnai_recorder serve --config $(RECORDER_CONFIG) --bind 127.0.0.1:$(RECORDER_PORT) $(if $(filter 1,$(WITH_DESKTOP)),--no-tray,)

recorder-test: $(RECORDER_PY)
	cd $(RECORDER_DIR) && $(RECORDER_PY) -m pytest -q --no-cov

setup: install recorder-install ui/node_modules desktop/node_modules $(UI_DIST)
	@echo "Ready. Next: make config (if needed), make models, then make up"

up: $(UI_DIST) $(if $(filter 1,$(WITH_DESKTOP)),desktop/node_modules,)
	@PA="$(PA)" CONFIG_FLAG="$(CONFIG_FLAG)" DEVICE_FLAG="$(DEVICE_FLAG)" PORT="$(or $(PORT),8787)" ARGS="$(ARGS)" \
	RECORDER_DIR="$(RECORDER_DIR)" RECORDER_CONFIG="$(RECORDER_CONFIG)" RECORDER_PORT="$(RECORDER_PORT)" \
	WITH_RECORDER="$(WITH_RECORDER)" WITH_DESKTOP="$(WITH_DESKTOP)" scripts/up.sh

build-all: build desktop-dist
	@echo "Built: dist/ (wheel + sdist with the HUD) and desktop/dist/ (AppImage)"

# Tests first, lint last (the repo still has style findings from before the HUD rewrite).
check-all: test ui-test desktop-test recorder-test lint

build: ui
	$(UV) build

clean:
	rm -rf dist build *.egg-info .pytest_cache .ruff_cache pawn_assistant/static/dist
	find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +
