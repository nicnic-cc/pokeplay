#!/bin/sh
# Virtual display, then mGBA with the Lua server loaded, so no one has to click Tools > Scripting.
# Saves go to /data: next to a read-only ROM, mGBA blocks on a "failed to open save file" dialog.
set -eu
: "${ROM:?set ROM to the .gba path}"
mkdir -p /data
Xvfb :99 -screen 0 640x480x24 -nolisten tcp &
sleep 1
exec mgba-qt -C savegamePath=/data -C savestatePath=/data -C screenshotPath=/data \
  --script "${SCRIPT:-/app/mGBA/mgba_server.lua}" "$ROM"
