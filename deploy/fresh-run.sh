#!/usr/bin/env bash
# Start the model over from the bedroom, the first moment it can walk, with an empty memory. From the repo root.
# The old memory goes to .data/old-<time>/; the runner must restart, or it would write its old memory back next turn.
set -euo pipefail
cd "$(dirname "$0")/.."

api() {
  docker exec pp python3 -c "import sys, urllib.request
p = sys.argv[1]
r = urllib.request.Request('http://127.0.0.1:8091' + p, data=None if p == '/status' else b'', method='GET' if p == '/status' else 'POST')
print(urllib.request.urlopen(r, timeout=5).read().decode())" "$1"
}

[ -f .data/states/fresh_start.ss0 ] || cp tests/states/bedroom.ss0 .data/states/fresh_start.ss0
api /pause >/dev/null
for _ in $(seq 180); do api /status | grep -q '"busy": false' && break; sleep 1; done
docker exec pp python3 -c "import socket
s = socket.create_connection(('127.0.0.1', 54322), timeout=5)
s.sendall(b'LOAD fresh_start\n')
reply = s.recv(200).decode().strip()
print('LOAD', reply)
raise SystemExit(reply != 'OK')"
if [ -f .data/memories.json ]; then
  old=.data/old-$(date +%Y-%m-%d-%H%M%S)
  mkdir -p "$old" && mv .data/memories.json "$old/"
  echo "old memory: $old/memories.json"
fi
docker exec pp pkill -f harness/run.py || true
for _ in $(seq 60); do api /status 2>/dev/null && exit 0; sleep 1; done
echo "runner did not come back in 60 s: docker logs --tail 30 pp" >&2
exit 1
