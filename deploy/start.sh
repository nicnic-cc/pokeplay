#!/bin/sh
# Virtual display, then mGBA with the Lua server loaded, so no one has to click Tools > Scripting.
# Our scripts: save/load states on :54322 (harness/savestate.lua), text speed kept on Fast (harness/textspeed.lua).
# Saves go to /data: next to a read-only ROM, mGBA blocks on a "failed to open save file" dialog.
set -eu
: "${ROM:?set ROM to the .gba path}"
mkdir -p /data
rm -f /tmp/.X99-lock  # left behind when the box restarts, and Xvfb refuses to start
Xvfb :99 -screen 0 720x480x24 -nolisten tcp &
sleep 1
# videoSync: with no sound card or real display the emulator is unpaced and ran at ~2.5x speed.
mgba-qt -f -C videoSync=1 -C savegamePath=/data -C savestatePath=/data -C screenshotPath=/data \
  --script "${SCRIPT:-/app/mGBA/mgba_server.lua}" --script /repo/harness/savestate.lua --script /repo/harness/textspeed.lua "$ROM" &

# The Scripting window opens on top of the game; a covered window captures as black.
until xdotool search --name '^Scripting$' >/dev/null 2>&1; do sleep 0.5; done
xdotool search --name '^Scripting$' windowmove %@ 3000 3000

# Live view on :8090: mGBA fills the 720x480 screen (3x the GBA's 240x160).
exec python3 /web/live.py
