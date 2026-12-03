"""Teaching a TM or HM outside battle (LeafGreen U v1.1): who can learn it from the ROM, whom the TEACH block
suggests, and the taps through START, BAG, the TM CASE and the party screen."""

import functools
import struct

import evolve
import game
import gametime
import tiles
from move_learn import SUMMARY_CALLBACK, score

LEARNSETS = 0x08252C14  # sTMHMLearnsets (pokefirered src/data/pokemon/tmhm_learnsets.h): a u64 per species
MACHINE_MOVES = 0x0845A034  # sTMHMMoves: the move in TM01 .. HM08, a u16 each
TM01, HM01, HM08 = 289, 339, 346  # item ids; a species' learnset bit is item - TM01
SPECIES_COUNT = 412  # entries in sTMHMLearnsets; the egg (412) is past them
BAG, TM_CASE, PARTY = "08107F31", "081318B5", "0811EBF1"  # callback2 of each screen
PARTY_SLOT = 0x0203B0A9  # gPartyMenu.slotId: the party screen's cursor
# gBagMenuState: u16 pocket, then u16 cursorPos[3] and itemsAbove[3]; the row is cursorPos + itemsAbove
BAG_POCKET, BAG_CURSOR, BAG_ABOVE = 0x0203AD02, 0x0203AD04, 0x0203AD0A
TM_ROW = 0x0203B114  # sTMCaseStaticResources: u16 selectedRow, then u16 scrollOffset
KEY_ITEMS = 1  # the bag's pockets, left to right: ITEMS, KEY ITEMS, POKE BALLS
MOVED = 0.6  # game seconds for a cursor to show a tap; a pocket's switch drops taps until it ends
SCREEN_WAIT = 3.0  # game seconds for a screen to come up after the tap that opens it
MESSAGES = 12.0  # game seconds of A presses through "learned" or "Poof!" back to the TM CASE
FADE = 1.0  # game seconds a screen fades in after callback2 changes: a tap before that is dropped
CLOSE = 3  # B presses from the TM CASE to the map: TM CASE, bag, START menu


@functools.cache
def _rom() -> bytes:
    return tiles._rom()  # it reads the file on each call


class TeachError(RuntimeError):
    """The teach can't go on: why, in words for the model."""


def isMachine(item: int) -> bool:
    return TM01 <= item <= HM08


def machineMove(item: int) -> int:
    rom = _rom()
    at = MACHINE_MOVES - tiles.ROM_BASE + 2 * (item - TM01)
    return struct.unpack_from("<H", rom, at)[0]


@functools.cache
def hmMoves() -> frozenset:
    return frozenset(machineMove(item) for item in range(HM01, HM08 + 1))


def canLearn(speciesId: int, item: int) -> bool:
    if not 0 < speciesId < SPECIES_COUNT:
        return False
    bits = struct.unpack_from("<Q", _rom(), LEARNSETS - tiles.ROM_BASE + 8 * speciesId)[0]
    return bool(bits >> (item - TM01) & 1)


def label(mon: dict) -> str:
    return f"{mon.get('nickname') or mon.get('species', '?')} ({mon.get('species', '?')}) Lv{mon.get('level', '?')}"


def candidates(book, party: list, item: int) -> list:
    """Every party member as a dict (slot, label, level, why, cost, free, forget), best pick first: those who
    can't learn it last, with why set. forget is the move name the best swap drops, for a full one."""
    move = book.move(machineMove(item))
    locked = hmMoves()
    out = []
    for slot, mon in enumerate(party):
        known = [book.move(m.get("id")) or book.move(m.get("name")) or {} for m in mon.get("moves") or []]
        entry = {"slot": slot, "label": label(mon), "level": int(mon.get("level") or 0), "why": "",
                 "cost": 0.0, "free": len(known) < 4, "forget": ""}
        if not canLearn(int(mon.get("species_id") or 0), item):
            entry["why"] = f"cannot learn {move['name']}"
        elif any(k.get("id") == move["id"] for k in known):
            entry["why"] = f"already knows {move['name']}"
        elif not entry["free"]:
            types = tuple(t for t in (mon.get("type1"), mon.get("type2")) if t)
            now = score(book, known, types)[0]
            swaps = [(score(book, [m for m in known if m is not k] + [move], types)[0], k["name"])
                     for k in known if k.get("id") not in locked]
            if not swaps:
                entry["why"] = "knows four HM moves, which cannot be forgotten"
            else:
                best, entry["forget"] = max(swaps)
                entry["cost"] = now - best
        out.append(entry)
    hm = item >= HM01
    return sorted(out, key=lambda c: (bool(c["why"]), hm and not c["free"], c["cost"], c["level"]))


def hunt(item: int, seen: dict, owned, reach) -> list:
    """Lines for an HM nobody in the party can learn. Only seen kinds, split by what `catch` can do, since it fails on
    any it can't reach and bag refuses a ball at an owned foe (decided 2026-10-30, user). reach: name -> map or None."""
    kinds: dict = {}
    for species, name in seen.items():
        if canLearn(species, item):
            kinds[name] = kinds.get(name, True) and species in owned  # both Nidorans decode to one name
    places = {name: reach(name) for name, have in kinds.items() if not have}
    lines = ["  Nobody in your party can learn it."]
    if near := [f"`catch {name.lower()}` ({where})" for name, where in places.items() if where]:
        lines.append(f"  Seen and in reach: {', '.join(near)}. A long walk stops at its step limit: repeat `catch`.")
    if far := [name for name, where in places.items() if not where]:
        lines.append(f"  Seen, but `catch` cannot reach them now: {', '.join(far)}.")
    if mine := [name for name, have in kinds.items() if have]:
        lines.append(f"  The Pokedex marks {', '.join(mine)} caught: it may be in a PC box.")
    if not kinds:
        lines.append("  You have seen no kind that can learn it yet.")
    return lines


def afterStone(party: list, bag: dict, item: int, move: str) -> list:
    """A line for each party member a stone in the bag evolves into a kind that can learn the move: the model did not
    tie the BAG line's "evolves" to an HM nobody could learn. Only stones in the bag, so nothing past what it holds."""
    out = []
    for stone in (e for e in bag.get("items") or [] if int(e.get("id") or 0) in evolve.stones()):
        for slot in evolve.fits(party, int(stone["id"])):
            if canLearn(evolve.target(int(party[slot].get("species_id") or 0), int(stone["id"])), item):
                out.append(f"  {slot + 1}. {label(party[slot])} can learn it after evolving with your {stone['name']}: "
                           f"`bag {stone['name'].lower()} {slot + 1}`, then `teach {move.lower()} {slot + 1}`.")
    return out


def block(book, state: dict, seen: dict, owned, reach) -> str:
    """TEACH: each HM in the bag whose move nobody in the party knows, who could carry it, and the pick, or where to
    find a kind that can (hunt). "" for none. seen, owned: the Pokedex's, by species id."""
    party = state.get("party") or []  # eggs too: the numbers are the party screen's, and canLearn turns eggs down
    known = {m.get("id") for mon in party for m in mon.get("moves") or []}
    hms = [i for i in (state.get("bag") or {}).get("tms_hms") or [] if HM01 <= int(i.get("id") or 0) <= HM08]
    lines = []
    for entry in hms:
        item = int(entry["id"])
        move = book.move(machineMove(item))
        if move is None or move["id"] in known:
            continue
        ranked = candidates(book, party, item)
        lines.append(f"  {entry['name']} holds {move['name']}, and nobody in your party knows it. An HM move cannot "
                     f"be forgotten later, so choose who carries it.")
        for c in ranked:
            room = (c["why"] or ("has a free move slot" if c["free"] else f"knows four moves: the swap that costs "
                                 f"least drops {c['forget']}"))
            lines.append(f"    {c['slot'] + 1}. {c['label']}: {room}")
        pick = next((c for c in ranked if not c["why"]), None)
        if pick is None:
            found = hunt(item, seen, owned, reach)  # its first line says nobody here can learn it
            lines.extend(found[:1] + afterStone(party, state.get("bag") or {}, item, move["name"]) + found[1:])
            continue
        drop = "" if pick["free"] else f" forget {pick['forget'].lower()}"
        lines.append(f"  PICK: `teach {move['name'].lower()} {pick['slot'] + 1}{drop}`. A free slot loses nothing, "
                     f"and the lower level keeps your strongest battlers' slots for their attacks.")
    if not lines:
        return ""
    return "\n".join(["TEACH  (command: teach <move> <party number or name> [forget <move>])", *lines])


def run(actions, book, item: int, slot: int, forget: int | None) -> str:
    """Teach the TM or HM item to party slot (forgetting move slot forget, for a full one), from the map: START,
    BAG, KEY ITEMS, TM CASE, the item's USE, the party member. Back on the map after. Raises TeachError."""
    client, state = actions.client, game.state(actions.client, rom=_rom())
    bag = state.get("bag") or {}
    keys = [i.get("name") for i in bag.get("key_items") or []]
    if "TM CASE" not in keys:
        raise TeachError("there is no TM CASE in your bag")
    machines = sorted((int(i["id"]) for i in bag.get("tms_hms") or []), key=lambda i: (i < HM01, i))  # HMs first
    move = book.move(machineMove(item))["name"]

    actions._menuTap("START")
    if not _pickLine(actions, "BAG"):
        _close(actions)
        raise TeachError("the START menu did not open on the map")
    _await(actions, BAG)
    # counted taps are not enough: one dropped during a pocket's switch once left the bag on ITEMS, and the A
    # meant for the TM CASE used an ESCAPE ROPE
    u16 = lambda at: struct.unpack("<H", client.peek(at, 2))[0]
    pocket = lambda: u16(BAG_POCKET)
    row = lambda: u16(BAG_CURSOR + 2 * KEY_ITEMS) + u16(BAG_ABOVE + 2 * KEY_ITEMS)
    if not (_aim(actions, pocket, KEY_ITEMS, "LEFT", "RIGHT") and _aim(actions, row, keys.index("TM CASE"))):
        _close(actions)
        raise TeachError("could not get the bag's cursor onto the TM CASE; nothing was used")
    actions._menuTap("A")
    if not _pickLine(actions, "USE"):
        actions._menuTap("A")  # USE is the top line, where the cursor opens
    if not _await(actions, TM_CASE):
        _close(actions)
        raise TeachError("the TM CASE did not open")
    if not _aim(actions, lambda: u16(TM_ROW) + u16(TM_ROW + 2), machines.index(item)):
        _close(actions)
        raise TeachError(f"could not get the TM CASE's cursor onto {move}; nothing was taught")
    actions._menuTap("A")
    # "HM01 CUT is selected." names the move: a last check before a TM is spent
    said = " ".join(str(game.screen(client).get("dialog_text") or "").split())
    if move.upper() not in said.upper() or not _pickLine(actions, "USE"):
        _close(actions)
        raise TeachError(f"the TM CASE's cursor did not land on {move}; nothing was taught")
    if not _await(actions, PARTY):
        _close(actions)
        raise TeachError("the party screen did not open")
    for _ in range(8):
        if client.peek(PARTY_SLOT, 1)[0] == slot:
            break
        actions._menuTap("DOWN")
    if client.peek(PARTY_SLOT, 1)[0] != slot:
        _close(actions)
        raise TeachError(f"could not get the party cursor onto number {slot + 1}; nothing was taught")
    actions._menuTap("A")
    if forget is not None:
        # the A on "Should a move be deleted...?" lands on YES, where the cursor opens
        if not _aUntil(actions, SUMMARY_CALLBACK):
            _close(actions)
            raise TeachError("the game did not open the move list to forget a move; check the party")
        if actions._aimList(forget) != forget or not actions._confirmList():
            _close(actions)
            raise TeachError("could not pick the move to forget; nothing was taught")
    _aUntil(actions, TM_CASE)
    _close(actions)
    return move


def _await(actions, cb2: str) -> bool:
    """Wait until callback2 is cb2, then for the screen's fade."""
    return _waitScreen(actions, lambda now: now == cb2)


def _waitScreen(actions, done) -> bool:
    expired = gametime.deadline(actions.client, SCREEN_WAIT)
    while not done(game.screen(actions.client).get("callback2")):
        if expired():
            return False
        gametime.sleep(actions.client, 0.1)
    actions._gameSleep(FADE)
    return True


def _aim(actions, read, want: int, less: str = "UP", more: str = "DOWN") -> bool:
    """Tap toward want, reading the cursor back after each tap until it shows; True once it is there."""
    # the cursor can start anywhere: the bag and the TM CASE remember their row
    for _ in range(abs(want - read()) + 8):
        now = read()
        if now == want:
            return True
        actions._menuTap(more if want > now else less)
        expired = gametime.deadline(actions.client, MOVED)
        while read() == now and not expired():
            gametime.sleep(actions.client, 0.05)
    return read() == want


def _menuWith(actions, words: str):
    """The list menu up once it has a line that says words, or None after SCREEN_WAIT."""
    expired = gametime.deadline(actions.client, SCREEN_WAIT)
    while (menu := actions._readMenu()) is None or words not in menu["lines"]:
        if expired():
            return None
        gametime.sleep(actions.client, 0.1)
    return menu


def _pickLine(actions, words: str) -> bool:
    """Aim the list menu up at the line that says words and press A; False with no such menu."""
    menu = _menuWith(actions, words)
    if menu is None:
        return False
    want = menu["lines"].index(words)
    for _ in range(len(menu["lines"]) + 2):
        if menu is None or menu["cursor"] == want:
            break
        actions._menuTap("DOWN" if want > menu["cursor"] else "UP")
        menu = actions._readMenu()
    if menu is None or menu["cursor"] != want:
        return False
    actions._menuTap("A")
    return True


def _aUntil(actions, cb2: str) -> bool:
    """A through the party screen's pages until callback2 is cb2. No A while a screen fades: one sent then would
    land on the screen coming up (an A on the move list picks a move)."""
    expired = gametime.deadline(actions.client, MESSAGES)
    while not expired():
        if game.screen(actions.client).get("callback2") == cb2:
            actions._gameSleep(FADE)
            return True
        mark = actions._inputMark()
        if not (mark and mark["fade"]):
            actions.client.tap("A", 4)
        gametime.sleep(actions.client, 0.4)
    return False


def _close(actions):
    """Back to the map from wherever the teach stopped. B on the move list asks "Stop trying to teach?": YES. The
    bag closes back to the START menu, which fades in after callback2 is back on the map."""
    if game.screen(actions.client).get("callback2") == SUMMARY_CALLBACK:
        actions._menuTap("B")
        _aUntil(actions, TM_CASE)
    for _ in range(CLOSE):
        if game.screen(actions.client).get("callback2") not in (BAG, TM_CASE, PARTY):
            break
        was = game.screen(actions.client).get("callback2")
        actions._menuTap("B")
        _waitScreen(actions, lambda now, was=was: now != was)
    if _menuWith(actions, "BAG") is None:
        return
    for _ in range(3):  # a B while the menu still fades in is dropped
        actions._gameSleep(FADE)
        actions._menuTap("B")
        if actions._readMenu() is None:
            return
