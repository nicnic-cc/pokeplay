# Remakes tests/states/ from a new game: presses A through the intro, saving at Oak's speech, your naming keyboard,
# and the bedroom once you can walk. In the box, with no in-game save in /data:
# docker exec pp python /repo/tests/make_states.py; then mv .data/states/*.ss0 tests/states/
import socket
import sys

sys.path.insert(0, "/app/mGBA")
sys.path.insert(0, "/app")
import game
import gametime
import rommaps
from mgba_client import MGBAClient
from naming_screen import isOpen
from offmap import INTRO_RAM, ramOf


def save(name):
    with socket.create_connection(("127.0.0.1", 54322)) as s:
        s.sendall(f"SAVE {name}\n".encode())
        print("SAVE", name, s.recv(200).decode().strip(), flush=True)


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
        elif not screen.get("dialog_active"):
            save("bedroom"); done.add("bedroom")
            break
        gba.tap("A")
        gametime.sleep(gba, 0.35)
print("saved:", sorted(done))
