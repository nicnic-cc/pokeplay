#!/usr/bin/env bash
# Test boxes pp-test-1..N, each with its own emulator, so tests run in parallel and never touch the live game in pp.
#   deploy/test-box.sh [N]                 (re)start N boxes (default 2), remove any above N
#   deploy/test-box.sh run [pytest args]   split the test ids (default: tests) across the boxes, one pytest per box
#   deploy/test-box.sh 0                   remove them all
# A box stops itself after IDLE seconds with no pytest, one_turn.py, hold.py or diff_parity.py in it: a forgotten box burns most of a core.
# Run from the repo root. No .data mount: tests copy states into /data/states, which must not be the live box's.
set -euo pipefail
# The freeze under load was mGBA's painter giving up on a frame (fixed by deploy/mgba-painter-retry.patch).
# 2 boxes passed three whole-suite runs with the patch; more were not tried with it. CPUs capped per box.
CPUS=2
IDLE=600
# PID 1 of the box: start.sh in the background, and this watch, whose exit stops the box.
# Matched by argument name, since the watch's own command line holds these words.
WATCH='
import os, sys, time
busy = {"pytest", "one_turn.py", "hold.py", "diff_parity.py"}
last = time.time()
while time.time() - last < float(sys.argv[1]):
    time.sleep(10)
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            args = open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace").split("\0")
        except OSError:
            continue
        if busy & {os.path.basename(a) for a in args}:
            last = time.time()
            break'
# With no GPU, mGBA draws through llvmpipe, 8 threads by default, at about 4x the emulation's CPU: one is enough.

boxes() { docker ps -a --format '{{.Names}}' | grep -E '^pp-test-[0-9]+$' | sort -t- -k3 -n || true; }

start() {
  local n=${1:-2} roms rom i name
  roms=$(cd rom 2>/dev/null && ls -- *.gba 2>/dev/null || true)
  [ -n "$roms" ] || { echo "no .gba in rom/" >&2; exit 1; }
  [ "$(printf '%s\n' "$roms" | wc -l)" -eq 1 ] || { echo "more than one .gba in rom/: keep one" >&2; exit 1; }
  rom=$roms
  for name in $(boxes); do docker rm -f "$name" >/dev/null; done
  for i in $(seq 1 "$n"); do
    # PYTHONDONTWRITEBYTECODE: the box is root on a bind mount, so its __pycache__ files would be root-owned in the
    # worktree and `git worktree remove` could not delete them.
    docker run -d --name "pp-test-$i" --cpus "$CPUS" -v "$PWD:/repo" -e ROM="/repo/rom/$rom" -e LP_NUM_THREADS=1 -e PYTHONDONTWRITEBYTECODE=1 pokeplay-test \
      sh -c 'sh /repo/deploy/start.sh & exec python3 -c "$1" "$2"' watch "$WATCH" "$IDLE" >/dev/null
  done
  # The emulator answers on 54322 once mGBA has loaded savestate.lua; capped, since a box that fails to boot never does.
  for i in $(seq 1 "$n"); do
    docker exec "pp-test-$i" python3 -c '
import socket, sys, time
end = time.time() + 60
while time.time() < end:
    try:
        socket.create_connection(("127.0.0.1", 54322), timeout=2).close()
        sys.exit(0)
    except OSError:
        time.sleep(0.5)
sys.exit("no emulator on 54322 after 60 s")' || { echo "pp-test-$i: emulator not up, see docker logs pp-test-$i" >&2; exit 1; }
  done
  echo "up: $(boxes | tr '\n' ' ')"
}

# Exits 1 when mGBA's emulation thread in box $1 made no progress over 3 s: a frozen emulator never comes back.
stalled() {
  docker exec "$1" python3 -c '
import glob, sys, time
def ticks():
    for t in glob.glob("/proc/[0-9]*/task/*"):
        try:
            if open(t + "/comm").read().strip() == "CPU Thread":
                f = open(t + "/stat").read().rsplit(")", 1)[1].split()
                return int(f[11]) + int(f[12])
        except OSError:
            pass
a = ticks(); time.sleep(3); b = ticks()
sys.exit(0 if a is not None and a == b else 1)' 2>/dev/null
}

run() {
  local names=() name ids n i out began status=0
  while read -r name; do [ -n "$name" ] && names+=("$name"); done \
    < <(docker ps --format '{{.Names}}' | grep -E '^pp-test-[0-9]+$' | sort -t- -k3 -n || true)
  n=${#names[@]}
  [ "$n" -gt 0 ] || { echo "no pp-test box running: deploy/test-box.sh [N] first" >&2; exit 1; }
  [ $# -gt 0 ] || set -- tests
  began=$(date +%s)
  if ! ids=$(docker exec -w /repo "${names[0]}" pytest -q -p no:cacheprovider --collect-only "$@" 2>&1); then
    printf '%s\n' "$ids" >&2; exit 1
  fi
  ids=$(printf '%s\n' "$ids" | grep '::' || true)
  [ -n "$ids" ] || { echo "no tests collected" >&2; exit 1; }
  out=$(mktemp -d)
  # Round-robin: a module's slow tests land on different boxes; module fixtures set up again in each.
  printf '%s\n' "$ids" | awk -v n="$n" -v out="$out" '{ print > (out "/" (NR - 1) % n ".ids") }'
  for i in $(seq 0 $((n - 1))); do
    [ -f "$out/$i.ids" ] || continue
    (set +e; tr '\n' '\0' < "$out/$i.ids" | xargs -0 docker exec -w /repo "${names[$i]}" pytest -q -p no:cacheprovider \
       > "$out/$i.log" 2>&1; echo $? > "$out/$i.rc") &
    echo $! > "$out/$i.pid"
  done
  # The watchdog, a safety net in case a freeze comes back: if the live game's emulator stalls, remove the boxes at once.
  # A test box's frozen emulator never comes back either: stop its pytest, so the run ends instead of timing out test by test.
  (while [ ! -f "$out/done" ]; do
     if docker ps --format '{{.Names}}' | grep -qx pp && stalled pp; then
       echo "pp's emulator stalled: test boxes removed" > "$out/stall"; docker rm -f "${names[@]}" >/dev/null; exit
     fi
     for i in $(seq 0 $((n - 1))); do
       [ -f "$out/$i.ids" ] && [ ! -f "$out/$i.rc" ] && [ ! -f "$out/$i.frozen" ] || continue
       if stalled "${names[$i]}"; then touch "$out/$i.frozen"; docker exec "${names[$i]}" pkill -f pytest || true; fi
     done
     sleep 2
   done) &
  watch=$!
  for i in $(seq 0 $((n - 1))); do [ -f "$out/$i.ids" ] && wait "$(cat "$out/$i.pid")" || true; done
  touch "$out/done"; wait "$watch"
  [ -f "$out/stall" ] && { cat "$out/stall" >&2; status=1; }
  for i in $(seq 0 $((n - 1))); do
    [ -f "$out/$i.rc" ] || continue
    if [ -f "$out/$i.frozen" ]; then
      status=1; echo "=== ${names[$i]}: emulator froze, its tests stopped: deploy/test-box.sh [N] starts fresh boxes"
    elif [ "$(cat "$out/$i.rc")" != 0 ]; then
      status=1; echo "=== ${names[$i]} failed:"; cat "$out/$i.log"
    else
      echo "=== ${names[$i]}: $(tail -n 1 "$out/$i.log")"
    fi
  done
  echo "wall time: $(($(date +%s) - began)) s on $n boxes"
  rm -rf "$out"
  exit $status
}

if [ "${1:-}" = run ]; then shift; run "$@"; else start "$@"; fi
