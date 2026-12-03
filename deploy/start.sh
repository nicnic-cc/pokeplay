#!/bin/sh
# Virtual display, then mGBA with the Lua server loaded, so no one has to click Tools > Scripting.
# Our scripts: save/load states on :54322 (mGBA/savestate.lua), text speed kept on Fast (mGBA/textspeed.lua).
# Saves go to /data: next to a read-only ROM, mGBA blocks on a "failed to open save file" dialog.
set -eu
: "${ROM:?set ROM to the .gba path}"
mkdir -p /data
rm -f /tmp/.X99-lock  # left behind when the box restarts, and Xvfb refuses to start
Xvfb :99 -screen 0 720x480x24 -nolisten tcp &
sleep 1
# videoSync: with no sound card or real display the emulator is unpaced and ran at ~2.5x speed.
# audioSync=0: on a machine with no audio device Qt cannot start its audio processor, and under audio sync the emulation thread
# then waits for samples nobody plays and stalls after the first frames (0% CPU, the Lua server never answers). videoSync paces the game.
mgba-qt -f -C videoSync=1 -C audioSync=0 -C savegamePath=/data -C savestatePath=/data -C screenshotPath=/data \
  --script "${SCRIPT:-/app/mGBA/mgba_server.lua}" --script /app/mGBA/savestate.lua --script /app/mGBA/textspeed.lua "$ROM" &

# The Scripting window opens on top of the game; a covered window captures as black.
until xdotool search --name '^Scripting$' >/dev/null 2>&1; do sleep 0.5; done
xdotool search --name '^Scripting$' windowmove %@ 3000 3000
# With no window manager, -f only hides the menu bar: mGBA stays at 2x in the middle of the screen, a black border around it.
xdotool search --name '^mGBA' windowmove %@ 0 0 windowsize %@ 720 480

# The model plays on its own (run.py, control API on 127.0.0.1:8091) when MODEL and OLLAMA_HOST are set.
# Exit 0 means POST /stop, so it stays stopped. Exit 3 (run.py ROM_REFUSED) means a wrong ROM, which a retry can't fix.
# Any other exit (a crash, a kill or a lost model) restarts it after 5 s.
# The wait doubles (up to 60 s) only while it keeps dying within a minute; a run that lasted resets it.
# Only the first start loads the newest saved state (the box just booted); a restart would roll the live game back.
if [ -n "${MODEL:-}" ] && [ -n "${OLLAMA_HOST:-}" ]; then
  (cd /app; wait=5; first=--load-newest; began=$(date +%s)
   while :; do
     code=0; python3 -u /app/run.py --model "$MODEL" --ollama-host "$OLLAMA_HOST" ${MODEL_API:+--model-api "$MODEL_API"} ${THINK:+--think "$THINK"} ${NUM_PREDICT:+--num-predict "$NUM_PREDICT"} ${NO_IMAGE:+--no-image} $first || code=$?
     [ "$code" -eq 0 ] && break
     [ "$code" -eq 3 ] && { echo "runner refused the ROM, not restarting"; break; }
     [ $(($(date +%s) - began)) -gt 60 ] && wait=5
     first=""; echo "runner exited, restarting in ${wait}s"; sleep "$wait"; began=$(date +%s); wait=$((wait * 2 > 60 ? 60 : wait * 2))
   done) &
fi

# Live view on :8090: mGBA fills the 720x480 screen (3x the GBA's 240x160).
exec python3 /web/live.py
