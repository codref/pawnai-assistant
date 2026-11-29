#!/usr/bin/env bash
# `make up`: recorder + assistant + desktop shell in one terminal.
# Output is prefixed per process; Ctrl+C (or any of them exiting) stops all three.
# A part that is already running (port answering, e.g. as a systemd service) is reused.
#
# Env (set by the Makefile): PA, CONFIG_FLAG, DEVICE_FLAG, PORT, ARGS,
# RECORDER_DIR, RECORDER_CONFIG, RECORDER_PORT, WITH_RECORDER, WITH_DESKTOP.
set -uo pipefail

PA="${PA:-uv run pawn-assistant}"; CONFIG_FLAG="${CONFIG_FLAG:-}"; DEVICE_FLAG="${DEVICE_FLAG:-}"; ARGS="${ARGS:-}"
RECORDER_DIR="${RECORDER_DIR:-../pawnai-recorder}"; RECORDER_CONFIG="${RECORDER_CONFIG:-${RECORDER_DIR}/.pawnai-recorder.yml}"
PORT="${PORT:-8787}"
RECORDER_PORT="${RECORDER_PORT:-8765}"
HUD="http://127.0.0.1:${PORT}"
pids=()

cyan=$'\e[36m'; red=$'\e[31m'; amber=$'\e[33m'; dim=$'\e[2m'; off=$'\e[0m'

say() { printf '%s[up]%s %s\n' "$dim" "$off" "$*"; }

prefix() { # prefix <tag> <colour>: label every line
  local tag="$1" colour="$2"
  while IFS= read -r line; do printf '%s%-5s%s %s\n' "$colour" "$tag" "$off" "$line"; done
}

answering() { curl -s -o /dev/null --max-time 1 "$1"; }

start() { # start <tag> <colour> <cmd...>
  local tag="$1" colour="$2"; shift 2
  ( "$@" 2>&1 | prefix "$tag" "$colour" ) &
  pids+=("$!")
}

stop_all() { # stop_all [exit code]: keeps a failure's code, 130 for Ctrl+C
  local rc="${1:-$?}"
  trap - INT TERM EXIT
  say "stopping…"
  for pid in "${pids[@]}"; do pkill -TERM -P "$pid" 2>/dev/null; kill -TERM "$pid" 2>/dev/null; done
  wait 2>/dev/null
  say "stopped"
  exit "$rc"
}
trap 'stop_all 130' INT TERM
trap stop_all EXIT

# ------------------------------------------------------------------ recorder
if [[ "${WITH_RECORDER:-1}" == 1 ]]; then
  if answering "http://127.0.0.1:${RECORDER_PORT}/health"; then
    say "recorder already answering on :${RECORDER_PORT}, reusing it"
  elif [[ ! -x "${RECORDER_DIR}/.venv/bin/python" ]]; then
    say "${amber}recorder skipped${off}: no venv in ${RECORDER_DIR} (run \`make setup\`)"
  elif [[ ! -f "${RECORDER_CONFIG}" ]]; then
    say "${amber}recorder skipped${off}: no config at ${RECORDER_CONFIG}"
  else
    rec_tray=()
    [[ "${WITH_DESKTOP:-1}" == 1 ]] && rec_tray=(--no-tray)  # the desktop tray shows REC
    start rec "$red" bash -c 'cd "$1" && shift && exec "$@"' _ "${RECORDER_DIR}" \
      "${RECORDER_DIR}/.venv/bin/python" -m pawnai_recorder serve \
      --config "${RECORDER_CONFIG}" --bind "127.0.0.1:${RECORDER_PORT}" "${rec_tray[@]}"
  fi
fi

# ------------------------------------------------------------------ assistant
if answering "${HUD}/health"; then
  say "assistant already answering on :${PORT}, reusing it"
else
  # shellcheck disable=SC2086  # flags are pre-split by make
  start pawn "$cyan" ${PA} serve ${CONFIG_FLAG} ${DEVICE_FLAG} --port "${PORT}" ${ARGS}
  say "waiting for the assistant (loading models can take a while)…"
  for _ in $(seq 1 180); do
    answering "${HUD}/health" && break
    # gave up early if it died
    kill -0 "${pids[-1]}" 2>/dev/null || { say "${red}assistant exited${off}"; exit 1; }
    sleep 1
  done
  answering "${HUD}/health" || { say "${red}assistant did not answer in 180 s${off}"; exit 1; }
fi
say "HUD at ${HUD}/"

# ------------------------------------------------------------------ desktop
if [[ "${WITH_DESKTOP:-1}" == 1 ]]; then
  start desk "$amber" bash -c 'cd desktop && exec ./node_modules/.bin/electron . --hud-url="$1"' _ "${HUD}"
else
  say "no desktop shell (WITH_DESKTOP=0): open ${HUD}/ in a browser"
fi

# Stop everything as soon as one part exits (or on Ctrl+C via the trap).
wait -n "${pids[@]}" 2>/dev/null
say "a process exited: stopping the others"
