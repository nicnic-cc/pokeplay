# Remakes tests/states/ from a new game: presses A through the intro, saving at Oak's speech, your naming keyboard,
# and the bedroom once you can walk. Run it in a test box, which boots a new game with no runner pressing buttons:
# deploy/test-box.sh 1 && docker exec pp-test-1 python /repo/tests/make_states.py; deploy/test-box.sh 0
import shutil
import socket
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, "/app/mGBA")
sys.path.insert(0, "/app")
import game
import gametime
import rommaps
from battle_ram import ramBox
from mgba_client import MGBAClient
from naming_screen import isOpen
from offmap import INTRO_RAM, ramOf


def save(name):
    with socket.create_connection(("127.0.0.1", 54322)) as s:
        s.sendall(f"SAVE {name}\n".encode())
        print("SAVE", name, s.recv(200).decode().strip(), flush=True)


BOX_STATES, STATES = Path("/data/states"), Path(__file__).resolve().parent / "states"
NAMES = ("intro_oak", "intro_naming", "bedroom")
OVERWORLD = "080565C9"  # callback2 once the map is up and the fade-in is over (mGBA/screens.json)

try:  # a runner presses buttons too, and its game is past the intro: the saves would land in the wrong spots
    urllib.request.urlopen("http://127.0.0.1:8091/status", timeout=2)
    sys.exit("a runner plays in this box: run make_states.py in a test box (deploy/test-box.sh 1)")
except OSError:
    pass

done = set()
with MGBAClient() as gba:
    for step in range(800):
        screen, state = game.screen(gba), game.state(gba, rom=rommaps.rom())
        if ramOf(state) == INTRO_RAM:
            # Twenty-odd presses in is past the title and menu, inside Oak's speech.
            if step >= 25 and not isOpen(screen) and "intro_oak" not in done:
                save("intro_oak"); done.add("intro_oak")
            if isOpen(screen) and "intro_naming" not in done:
                save("intro_naming"); done.add("intro_naming")
        # ramBox is the box test the harness plays by: the text buffer keeps Oak's last words after his box closes.
        elif screen["callback2"] == OVERWORLD and ramBox(gba, OVERWORLD, False) == "":
            save("bedroom"); done.add("bedroom")
            break
        # The bedroom starts facing the NES, where A opens its text again: B closes a box and opens none.
        gba.tap("A" if ramOf(state) == INTRO_RAM else "B")
        gametime.sleep(gba, 0.35)
print("saved:", sorted(done))
STATES.mkdir(exist_ok=True)
for name in sorted(done):
    shutil.copy(BOX_STATES / f"{name}.ss0", STATES / f"{name}.ss0")
missing = [name for name in NAMES if name not in done]
sys.exit(f"not saved: {missing}" if missing else None)
