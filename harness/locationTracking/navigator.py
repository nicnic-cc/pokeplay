"""
Closed-loop navigation runtime for the LLM player.

Ties together the three pieces:
    * mGBA server (button taps + screenshots + GAME_STATE), via MGBAClient,
    * LocationTracker (the map name and tile from the RAM position),
    * Pathfinder (semantic plans: nearest PC, where to catch X, items, landmarks).

The high-level entry points (goTo / goHeal / goCatch / collect) each run a
verify-and-replan loop: take ONE step, re-observe, confirm the player actually
moved as expected, and replan on drift (NPC bumps, ledges, blocked tiles).
Open-loop direction lists are too brittle for an agent, so nothing here trusts a
precomputed path beyond the next step.

Movement accounts for the turn-then-move quirk: a short tap in a direction the
player isn't already facing only rotates the avatar. A full tap (16 frames)
turns and walks; see _step for how a tap that went nowhere is told apart from a
genuinely blocked tile, and _face for turning without walking.

A battle (in_battle) or a map the tracker can't name is reported as an
interruption rather than fought - the operator or a battle module handles that.

Usage:
    from navigator import Navigator
    with Navigator() as nav:              # connects to 127.0.0.1:54321
        print(nav.goHeal())               # walk into the nearest Pokemon Center
        print(nav.goCatch("Pikachu"))     # walk to the nearest grass with Pikachu
        print(nav.goTo("PewterGym"))      # walk to a landmark

    python navigator.py                   # interactive test console
"""

import contextlib
import io
import itertools
import os
import struct
import sys
import time
from collections import defaultdict
from typing import Any, NamedTuple

import boulders
from locationTracker import LocationTracker
from pathfinder import BLOCKED, RETURN_TARGET, WALK_THROUGH_OBJECT_CATEGORIES, Pathfinder, ballsOf, forcedOf

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import dialog
import gametime
import menus
import npcs
import rommaps
import tiles
from offmap import SAVE_BLOCK1_PTR

# Reuse the existing mGBA client for the wire protocol.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'mGBA'))
from mgba_client import MGBAClient, MGBAError, print_game_state

# Story flags 0x500-0x7FF are one bit per trainer id (mgba_server.lua's
# TRAINER_FLAGS_START); a set bit means that trainer has been beaten.
TRAINER_FLAGS_START = 0x500
TRAINER_FLAGS_END = 0x7FF

# Elite Four room flag -> that member's trainer ids (first run, rematch). A loss clears the room flag but not the
# trainer flags, and the member's fight starts on talk only while the room flag is clear.
ELITE_FOUR_ROOMS = {0x4B8: (410, 735), 0x4B9: (411, 736), 0x4BA: (412, 737), 0x4BB: (413, 738)}

# Inverse of pathfinder.DIRECTIONS, in screen terms.
STEP_DELTA = {'Up': (0, -1), 'Down': (0, 1), 'Left': (-1, 0), 'Right': (1, 0)}
OPPOSITE = {'Up': 'Down', 'Down': 'Up', 'Left': 'Right', 'Right': 'Left'}

# Field capability -> (move a party member must know, badge flag the game checks): pokefirered party_menu.c checks
# FLAG_BADGE01_GET + its FIELD_MOVE_ id. Only moves the walk performs are here: a plan through a boulder with no
# one to push it walks into it and stops.
FIELD_MOVES = {'cut': ('CUT', 0x821), 'surf': ('SURF', 0x824), 'strength': ('STRENGTH', 0x823),
               'rocksmash': ('ROCK SMASH', 0x825), 'waterfall': ('WATERFALL', 0x826)}
CUT_TREE = 95  # OBJ_EVENT_GFX_CUT_TREE
SMASH_ROCK = 96  # OBJ_EVENT_GFX_ROCK_SMASH_ROCK
YES_NO = ["YES", "NO"]
CUT_TIME = 8.0  # game seconds from A at a tree to its removeobject: two pages, YES, "used CUT!", the animation
SMASH_TIME = 10.0  # game seconds from A at a rock to its removeobject: two pages, YES, the animation, the encounter roll
PICKUP_TIME = 8.0  # game seconds from A at an item ball to its text gone: "found X", the fanfare, "put X in the POCKET"
SURF_TIME = 8.0  # game seconds from A at the shore to standing on the water: the question, YES, "used SURF!", the hop
WATERFALL_TIME = 15.0  # game seconds from A at the falls to the tile above the run: question, YES, the climb
STRENGTH_ON = 0x805  # FLAG_SYS_USE_STRENGTH: set by A at a boulder and YES, cleared by every warp
STRENGTH_TIME = 8.0  # game seconds from A at a boulder to Strength on: the question, YES, the cry
PUSH_TIME = 3.0  # game seconds for a pushed boulder to move, and a floor switch's script to let go after
LOCK_SETTLE = 0.6  # game seconds a lock may take to let go before it counts as holding the player (a warp's)
PUSH_TRIES = 3  # pushes that move nothing before the walk stops
# VAR_MAP_SCENE_FUCHSIA_CITY_SAFARI_ZONE_ENTRANCE is 2 from paying in until the gate lets the player out: on the gate's
# map it runs ..._EventScript_ExitEarly, "Are you going to leave the SAFARI ZONE early?" (pokefirered)
SAFARI_GATE, SAFARI_SCENE_VAR, SAFARI_INSIDE = "FuchsiaCity_SafariZone_Entrance", 0x406E, 2
LEAVE_SAFARI_TIME = 8.0  # game seconds from the question to standing outside: YES, "Please return...", two steps down

# Consecutive blocked steps before we stop rather than burn the step budget.
BLOCKED_LIMIT = 4

# Every wait below is in game seconds (gametime): a slow emulator would read a door as a wall.

# How long to wait when people block the only way, before looking again.
PEOPLE_WAIT = 2

# What a walk says when people or a scripted stop end it.
# sLockFieldControls (pokefirered script.c; IWRAM on LeafGreen v1.1, after the two 0x74-byte script
# contexts at 0x03000EB0): set while a script, a box or a field menu like the PC's holds the player.
FIELD_LOCK = 0x03000F9C
DYNAMIC_WARP = 0x14  # SaveBlock1.dynamicWarp (pokefirered global.h): map group, map number, ...: where a lift's doors lead
LIFT_MENU = 2.0  # game seconds for a lift's floor menu to come up after A on its panel
LIFT_RIDE = 8.0  # and for the ride it starts to end
FERRY_RIDE = 60.0  # game seconds from a sailor's first A to the harbor's map: its lists, the boarding text, the crossing
FERRY_PAGE = 0.5  # after an A on a list's line, for it to close before the next list is read
MENU_TAP_FRAMES, MENU_TAP_DELAY = 4, 0.15  # as player_ai's: a same-key tap sent inside a hold is lost
# in_battle turns on only after the encounter's swirl, which follows the step that started it; the field lock is
# on from that step (pokefirered DoStandardWildBattle), so a walk that failed with it on waits this long for one
BATTLE_SWIRL = 4.0

BOX_STOP = ("an event or a person stopped you and a text box is up: read it with A, "
            "it may say what to do next")
STANDING = "someone is standing at {tile}: talk to them with A or go around"
BOULDER_STAYS = "It returns to its start once you leave the floor"
# what their movement type says now (rommaps.STANDING): a beaten grunt who faces down was pushed into 20 times
MAY_MOVE, STAYS = " (they may move on)", " (they stay where they are)"
CROWDED = ("people are in the way at {tiles}: wait for them to move, talk to them "
           "with A, or go another way")
CROWDED_STILL = "people are in the way at {tiles}: talk to them with A or go another way" + STAYS
THINGS_IN_WAY = "{what} in the way at {tiles}: check with A or go around"

# Presses allowed to talk a conversation out, and the pause between them. Mom
# and the nurses run three or four pages around the healing animation, so a
# dozen is slack; the cap is only there so a box that never closes can't press A
# forever. The settle matters more than it looks: a press landing inside the
# previous one's animation is swallowed, and a swallowed press reads as a page
# that refused to turn.
CONVERSE_PRESS_LIMIT = 14
CONVERSE_SETTLE = 0.45
# How long to let a box appear before believing there isn't one. A box that has
# been asked for but not yet drawn looks exactly like no box at all, so a single
# read taken straight after the A press that summoned it always says "closed" -
# which declares the conversation over before it has started.
CONVERSE_OPEN = 1.0
CONVERSE_OPEN_DELAY = 0.25  # wall seconds between looks

# Steps to pace across encounter terrain before giving up on a wild appearing.
# Gen 3 rolls for an encounter when a step *completes onto* an encounter tile -
# turning in place does not roll - so rerolling means actually walking, back and
# forth between two tiles. Encounter rate on a normal route is high enough that
# a few dozen steps is generous; the cap only exists so a mis-tagged tile can't
# pace forever.
REROLL_LIMIT = 60

# A tap returns when its frames elapse, but the consequence can lag well past
# that: walking onto a door plays a warp fade lasting far longer than the tap.
# Reading position immediately would call that successful warp "blocked", so a
# step waits this long for the position to settle before giving up on it. A turn
# in place has no animation to outlast, so it waits far less.
# Only paid when a step appears to have gone nowhere, which means either a warp
# fade is running or the tile really is blocked. Every other outcome - a turn, a
# normal walk - is settled by a single immediate read with no waiting at all.
SETTLE_DELAY = 0.05     # wall seconds between looks
STEP_SETTLE = 1.2       # enough for a door warp

# How long the walk animation keeps running after RAM has committed to the
# destination tile. Taps sent inside it are swallowed by the game, and a
# swallowed tap is indistinguishable from a wall.
#
# Measured on this ROM by stepping back and forth along an empty stretch of
# Route 1, 36 steps per interval: at 0.20s a third of the steps were still
# being dropped, at 0.25s and beyond none were. 0.30 keeps a margin.
STEP_ANIMATION = 0.30
SLIDE_LIMIT = 15.0  # game seconds a spin or an ice slide may run before the walk replans anyway

# The longest hold that turns the player without walking. Measured on this ROM
# from rest on open ground: 2-8 frames turn, 10 and up turn and walk, 1 does
# nothing. Facing that way already, any hold walks.
TURN_FRAMES = 4

# A planned path crosses maps by listing a tile on one map followed by a tile on
# the next, and _pathToDirections emits nothing for that pair - it assumes that
# arriving on the door tile is enough, which is true walking *into* a building
# from the street and false almost everywhere else. Leaving a house needs one
# more press Down into the doorway; a staircase landing needs a step onto the
# steps; a route boundary needs the step across it. All three targets are marked
# blocked or lie off the edge of the map image, so no path will ever contain
# them, and without help the walk loop stands on the threshold replaying the
# next map's directions on this one - which is what "it paces over the door and
# never leaves" looks like from the outside.
#
# Rather than teach the planner about warp geometry it has no data for, the step
# is discovered here: try the ways *into* the wall and keep the one where the
# map id actually changes. One tap the next time we cross the same threshold.
WARP_ENTRY = 1.2
WARP_SETTLE = 1.0        # of "has the arrival animation finished yet"
WARP_STILL = 0.1         # unmoved this long: the arrival animation has finished
WARP_LOCK = 3.0          # Rocket Hideout B1F's arrival holds the controls 1.8 s after the player stands still
# A door takes the step onto its tile, then changes the map ~1 s later, past
# WARP_ENTRY: Pallet's house door changed the map 1.05 s after the step onto it.
DOOR_WAIT = 2.0


class Entered(NamedTuple):
    """A map a fix landed on: the tile it first landed on, and whether the player came from another map."""
    map: str
    tile: tuple
    walked: bool


class Navigator:
    def __init__(self, host='127.0.0.1', port=54321, connect=True,
                 pathfinder=None, tracker=None, client: Any = None):
        self.pf = pathfinder or Pathfinder()
        self.tracker = tracker or LocationTracker()
        self.client: MGBAClient = client  # None only with connect=False, where no walk runs
        if self.client is None and connect:
            self.client = MGBAClient(host=host, port=port)

        # Runtime state.
        self.warpStack = []          # [{"map":, "tile":[col,row]}]
        self.collectedItems = set()  # {(map, col, row)}
        self.facing = None           # 'Up'/'Down'/'Left'/'Right', None if unknown
        self._lastMap = None
        self._lastTile = None
        # {"map", "tile", "from", "left"}: the first fix on this map, the map before it and the last fix there,
        # for the places list's way back
        self.cameIn = None
        # Every map a fix landed on since the walkthrough last took them (takeEntered): one command can cross a town.
        self.entered: list[Entered] = []
        self.walked = defaultdict(set)  # (bank, number) -> RAM tiles stepped on: a player remembers where they have been
        # (map, tile) -> direction that crosses it: each ROM warp's press, else _enterWarp guesses it
        self._warpEntry = {(name, tuple(c["fromTile"])): c["press"]
                           for name, conns in self.pf.connections.items() for c in conns if "press" in c}
        self._learned = (None, [])   # (mapName, [[col, row, direction]]) refused steps added to its blockedSteps
        self._legs = {}  # (map, boulder tiles, target) -> (pushes left, (next map, tile) or None): see _boulderPlan
        # Cleared if the server predates POSITION, or the injected client
        # doesn't implement it; either way we fall back to GAME_STATE.
        self._hasPosition = hasattr(self.client, 'position')

        # Which maps are shared interiors (have an '@return' exit).
        self.sharedInteriors = {
            m for m, conns in self.pf.connections.items()
            if any(c.get('toMap') == RETURN_TARGET for c in conns)}

    def close(self):
        if self.client is not None:
            self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, excType, exc, tb):
        self.close()
        return False

    # ── emulator I/O ──────────────────────────────────────────────────────
    def _gameState(self):
        """Current GAME_STATE dict, or None if unavailable."""
        if self.client is None:
            return None
        try:
            return self.client.game_state()
        except (MGBAError, ConnectionError, ValueError):
            return None

    def beatenTrainers(self):
        """Set of trainer ids already beaten, or None if it can't be read.

        Beating trainer N sets story flag TRAINER_FLAGS_START + N, so one FLAGS
        read over the trainer range answers it for every trainer at once. None
        (old server, no connection) means "don't know", and callers must then
        prune nothing rather than everything.
        """
        if self.client is None or not hasattr(self.client, 'flags'):
            return None
        try:
            reply = self.client.flags(TRAINER_FLAGS_START, TRAINER_FLAGS_END)
        except (MGBAError, ConnectionError, ValueError):
            return None
        return {int(f, 16) - TRAINER_FLAGS_START for f in reply.get('set', [])}

    def standingTrainers(self):
        """beatenTrainers less the Elite Four members whose room flag is clear: they are there to fight again."""
        beaten = self.beatenTrainers()
        if not beaten or not any(t in beaten for ids in ELITE_FOUR_ROOMS.values() for t in ids):
            return beaten
        try:
            reply = self.client.flags(min(ELITE_FOUR_ROOMS), max(ELITE_FOUR_ROOMS))
        except (MGBAError, ConnectionError, ValueError):
            return beaten
        won = {int(f, 16) for f in reply.get('set', [])}
        return beaten - {t for room, ids in ELITE_FOUR_ROOMS.items() if room not in won for t in ids}

    def _tap(self, button, frames=16):
        if self.client is not None:
            self.client.tap(button, frames)

    def _positionState(self):
        """Cheap {map_bank, map_number, x, y, facing, in_battle}, or None.

        Falls back to GAME_STATE against an mgba_server.lua predating POSITION,
        so an un-reloaded script still works - just slowly, since that reply
        carries the whole party and bag.
        """
        if self.client is None:
            return None
        if self._hasPosition:
            try:
                return self.client.position()
            except MGBAError:
                self._hasPosition = False
                print("navigator: this mgba_server.lua has no POSITION command. "
                      "Reload the script in mGBA for much faster stepping; "
                      "using GAME_STATE meanwhile.")
            except (ConnectionError, ValueError):
                return None
        return self._gameState()

    def _ramPos(self, state=None):
        """(bank, number, x, y) straight from game RAM, or None.

        This is the authoritative position - unlike the tracker's tile it needs
        no screenshot and no template match, which makes it the right thing to
        poll when all we're asking is "did that tap actually move us?".
        """
        st = state if state is not None else self._positionState()
        if not st:
            return None
        # POSITION is flat; GAME_STATE nests the same fields under 'player'.
        p = st.get('player', st)
        if p.get('x') is None or p.get('y') is None:
            return None
        return (p.get('map_bank'), p.get('map_number'), p['x'], p['y'])

    def _facingNow(self, state=None):
        """The way the player faces, from RAM; the guess in self.facing when the
        server can't say (a script predating POSITION's facing, or GAME_STATE).
        """
        st = state if state is not None else self._positionState()
        return (st or {}).get('facing') or self.facing

    # ── observation ───────────────────────────────────────────────────────
    def observe(self):
        """One observation: (fix, state). fix is None in battle or on an unknown map.

        `state` is the cheap POSITION dict, not full GAME_STATE. The fix is the
        RAM position: the map from its bank and number, the tile from RAM x, y.
        """
        state = self._positionState()
        if state and state.get('in_battle'):
            return None, state

        fix = self.tracker.locateFromState(state)
        if fix:
            tile = tuple(fix['tile'])
            self._trackWarp(fix['mapName'], tile)
            self._lastTile = tile
        return fix, state

    def locate(self):
        """Observe the world: returns a fix dict or None (battle/dialog/unknown)."""
        return self.observe()[0]

    def loaded(self):
        """A state was loaded: the maps walked before it and the warps taken were in another game. Kept, the next
        fix read as a walk in from the old map, and the places list marked an exit "the way you came in"."""
        self.warpStack, self.cameIn, self.facing, self.entered = [], None, None, []
        self._lastMap = self._lastTile = None
        self.walked.clear()

    def takeEntered(self) -> list[Entered]:
        """The maps entered since the last call, emptied."""
        entered, self.entered = self.entered, []
        return entered

    def _trackWarp(self, mapName, tile):
        """Maintain the warp stack across shared-interior entries/exits."""
        if mapName == self._lastMap:
            return
        # The first fix after a start or a Load is no step onto the map: counted as one, a Load would add an arrival.
        self.entered.append(Entered(mapName, tile, self._lastMap is not None))
        if self._lastMap is not None:
            self.cameIn = {"map": mapName, "tile": tile, "from": self._lastMap, "left": self._lastTile}
        if (mapName in self.sharedInteriors and self._lastMap is not None
                and self._lastTile is not None):
            # Entered a shared interior - remember where we came from.
            self.warpStack.append({"map": self._lastMap, "tile": list(self._lastTile)})
        elif self.warpStack and mapName == self.warpStack[-1]["map"]:
            # Returned to the map on top of the stack - pop it.
            self.warpStack.pop()
        self._lastMap = mapName

    def inferCapabilities(self, gameState):
        """Field capabilities the game allows now: a party member knows the move and its badge is held."""
        caps = set()
        if not gameState or self.client is None:
            return caps
        known = {m.get('name') for mon in gameState.get('party') or [] for m in mon.get('moves') or []}
        for cap, (move, flag) in FIELD_MOVES.items():
            if move not in known:
                continue
            try:
                if self.client.flags(flag, flag).get('set'):
                    caps.add(cap)
            except (MGBAError, ValueError):
                pass
        return caps

    # ── movement primitives ───────────────────────────────────────────────
    def _step(self, direction):
        """Walk one tile, working around the turn-then-move quirk.

        A tap in a direction the player isn't facing only rotates the avatar, so
        a tap that leaves the position unchanged is ambiguous: we either just
        turned, or the tile ahead is blocked. Rather than dig facing out of RAM,
        this taps and watches the RAM position - the cheapest reliable oracle we
        have. Because a tap always *ends* with the player facing `direction`, the
        cached facing collapses the common case (walking a straight line) back to
        one tap per tile, and only a change of direction pays for two.

        Returns 'moved', 'blocked', or 'unknown' (no position feed to verify).
        """
        state = self._positionState()
        before = self._ramPos(state)
        wasFacing = self._facingNow(state)
        self._tap(direction)
        self.facing = direction

        if before is None:
            # No position feed to verify against; the caller's re-observe decides.
            return 'unknown'

        if wasFacing != direction:
            # That tap was spent turning, so the position is *expected* to be
            # unchanged. Check once and move on - waiting out the warp budget
            # here would spend 1.5s per direction change on a move that was
            # never coming.
            pos = self._ramPos()
            if pos is not None and pos != before:
                return self._moved(before, pos)   # we were already facing it
            self._tap(direction)                  # now the actual step

        # RAM commits to the destination tile as the walk begins, so a real move
        # shows up on the very next read. Only a warp (a fade far longer than
        # the tap) or a genuine block leaves it unchanged - and waiting is the
        # only thing that tells those two apart.
        pos = self._ramPos()
        if pos is not None and pos != before:
            return self._moved(before, pos)
        after = self._awaitChange(before, STEP_SETTLE)
        if after != before:
            return self._moved(before, after)

        # Drop the cached facing: if it was stale (a cutscene or NPC spun us)
        # the next attempt re-probes instead of re-deciding "blocked" forever.
        self.facing = None
        return 'blocked'

    def _slides(self, mapName, tile, direction):
        """Whether the step from ``tile`` lands on a spin arrow or ice, which move the player on by themselves."""
        dx, dy = STEP_DELTA[direction]
        return forcedOf(self.pf.tileData.get(mapName, {})).get((tile[0] + dx, tile[1] + dy), 'stop') != 'stop'

    def _awaitRest(self):
        """Wait out a slide: replanned from a tile passed on the way, the next tap is swallowed and reads as a wall.
        A spin moves a tile every 8 frames, well inside one STEP_ANIMATION."""
        expired = gametime.deadline(self.client, SLIDE_LIMIT)
        pos = self._ramPos()
        while not expired():
            gametime.sleep(self.client, STEP_ANIMATION)
            now = self._ramPos()
            if now == pos:
                return
            pos = now

    def _liftAhead(self, plan, curMap):
        """The lift or ferry connection the plan leaves ``curMap`` by, or None."""
        path = plan.get('path') or []
        for here, there in itertools.pairwise(path):
            if there[0] != here[0]:
                return None if here[0] != curMap else next(
                    (c for c in self.pf.connections.get(curMap, []) if c.get('type') in ('lift', 'ferry')
                     and c['toMap'] == there[0] and tuple(c['fromTile']) == here[1:] and tuple(c['toTile']) == there[1:]),
                    None)
        return None

    def _liftSet(self, lift):
        """Whether the lift's doors lead to its floor now: the save's dynamic warp is that map. A ferry has no
        doors: its sailor takes the player there."""
        if self.client is None or lift['type'] == 'ferry':
            return False
        saveBlock = int.from_bytes(self.client.peek(SAVE_BLOCK1_PTR, 4), 'little')
        return tuple(self.client.peek(saveBlock + DYNAMIC_WARP, 2)) == rommaps.need().maps[lift['toMap']]

    def _panelPlan(self, curMap, curTile, lift, caps):
        """The shortest plan to face one of the lift's panels, or None."""
        plans = [p for p in (self.pf.planToTile(curMap, curTile, curMap, tuple(at), capabilities=caps, interact=True)
                             for at in lift['panels']) if p['found']]
        return min(plans, key=lambda p: len(p['directions']), default=None)

    def _menuTap(self, button):
        self._tap(button, MENU_TAP_FRAMES)
        gametime.sleep(self.client, MENU_TAP_DELAY)

    def _ride(self, lift, curMap):
        """Pick the lift's floor on the panel faced; True once its doors lead there. Silph Co's floor list is no
        sMenu (menus.read) and does not wrap, so its cursor goes to the top first. A panel faced Up may be open
        already: the held step reads it."""
        if menus.read(self.client) is None and not self._boxNow():
            self._tap('A')
        expired = gametime.deadline(self.client, LIFT_MENU)
        while (menu := menus.read(self.client)) is None and not expired():
            gametime.sleep(self.client, MENU_TAP_DELAY)
        if menu is None:
            lines = {c['line'] for c in self.pf.connections[curMap] if c.get('type') == 'lift'}
            for _ in range(max(lines) + 2):
                self._menuTap('UP')
            for _ in range(lift['line']):
                self._menuTap('DOWN')
        else:
            for _ in range(len(menu['lines']) + 1):
                if menu is None or menu['cursor'] == lift['line']:
                    break
                self._menuTap('DOWN' if lift['line'] > menu['cursor'] else 'UP')
                menu = menus.read(self.client)
        self._menuTap('A')
        expired = gametime.deadline(self.client, LIFT_RIDE)
        while self.controlsLocked() and not expired():
            gametime.sleep(self.client, MENU_TAP_DELAY)
        return self._liftSet(lift)

    def _sail(self, ferry):
        """Talk to the sailor faced and pick the harbor on the lists it puts up; True once the map is the harbor's.
        A line that names no harbor, and is not the last (EXIT), is OTHER's: it goes on to the next list. A is
        pressed only on a list's line, a text waiting for it, and once the harbor is picked the boarding text,
        since a press while a list comes up would pick its first line."""
        aim = _words(ferry['toMap'].split('-', 2)[2])
        there = rommaps.need().maps[ferry['toMap']]
        harbors = [_words(name.split('-', 2)[2]) for name in rommaps.need().names.values()
                   if name.split('-', 2)[2] in rommaps.SEAGALLOP_MAPS]
        if menus.read(self.client) is None and not self._boxNow():
            self._tap('A')
        expired = gametime.deadline(self.client, FERRY_RIDE)
        picked = False
        while not expired():
            if (self._ramPos() or (None,) * 2)[:2] == there:
                return True
            menu = menus.read(self.client)
            if menu is None:
                if dialog.boxState(self.client) == "waiting" or picked and self._boxNow():
                    self._tap('A')
                gametime.sleep(self.client, MENU_TAP_DELAY)
                continue
            words = [_words(line) for line in menu['lines']]
            names = [w for w in words if w and any(h.startswith(w) for h in harbors)]
            line = next((i for i, w in enumerate(words) if w and aim.startswith(w)),
                        next((i for i, w in enumerate(words[:-1]) if w not in names), None))
            if line is None:
                return False
            for _ in range(len(words) + 1):
                if menu is None or menu['cursor'] == line:
                    break
                self._menuTap('DOWN' if line > menu['cursor'] else 'UP')
                menu = menus.read(self.client)
            self._menuTap('A')
            picked = bool(words[line]) and aim.startswith(words[line])
            gametime.sleep(self.client, FERRY_PAGE)
        return (self._ramPos() or (None,) * 2)[:2] == there

    def _awaitChange(self, before, seconds):
        """Poll the RAM position until it changes, or we run out of patience.

        Returns the settled position - equal to `before` when nothing happened,
        which is the only thing that legitimately means "blocked". Readings of
        None (GAME_STATE briefly unavailable mid-transition) are ignored rather
        than mistaken for movement.
        """
        expired = gametime.deadline(self.client, seconds)
        pos = self._ramPos()
        while pos is None or pos == before:
            if expired():
                break
            time.sleep(SETTLE_DELAY)
            pos = self._ramPos()
        return pos if pos is not None else before

    def _moved(self, before, after):
        # RAM commits to the destination as the walk *begins*, so we get here
        # with the avatar still sliding between two tiles. Returning now hands
        # the caller a green light to tap again mid-slide, where the tap is
        # swallowed - and a swallowed tap looks exactly like a wall. That is how
        # `move right 5` reports "walked 1, then hit something solid" in the
        # middle of an empty road, every other step, anywhere on the map.
        #
        # Waiting here is not a cost. Without it every second step spends
        # STEP_SETTLE - a full second - proving a wall that was never
        # there, which is four times longer than the wait it replaces.
        for bank, number, x, y in (before, after):
            self.walked[bank, number].add((x, y))
        gametime.sleep(self.client, STEP_ANIMATION)
        if after[:2] != before[:2]:
            # Crossed onto another map. The id flips at the start of the
            # transition, and the game picks our facing on arrival.
            self._settleAfterWarp()
            self.facing = None
        return 'moved'

    def _enterWarp(self, mapName, tile, targetMap):
        """Step into the warp we're standing on. True once the map id changes.

        The direction is unknown - the planner has no data on which way a door
        faces - so this tries the ones that lead off the map or into a tile the
        grid calls solid, which is where a warp always hides. Walking into a
        wall costs nothing when it isn't one, and the RAM map id says plainly
        whether it was.
        """
        before = self._ramPos()
        if before is None:
            return False

        known = self._warpEntry.get((mapName, tile))
        candidates = [known] if known else self._warpCandidates(mapName, tile)
        for direction in candidates:
            # Two taps, checked between: the first may only turn us to face the
            # doorway (the same quirk _step works around), and the second is the
            # step through it. A tap into a wall costs nothing when the guess is
            # wrong, which is what makes trying directions viable at all.
            for _attempt in range(2):
                self._tap(direction)
                self.facing = direction
                after = self._awaitChange(before, WARP_ENTRY)
                if after is not None and after[:2] != before[:2]:
                    if (mapName, tile) not in self._warpEntry:
                        print(f'navigator: {mapName} {tile} -> {targetMap} '
                              f'needs a {direction} press to trigger; '
                              f'remembering that.')
                    self._warpEntry[(mapName, tile)] = direction
                    self._settleAfterWarp()
                    self.facing = None   # the game picks our facing on arrival
                    return True
        return self._awaitDoor(before)

    def _enterHop(self, hop):
        """Press the warp's own direction until the player lands elsewhere on the same map. True once they have.
        The first tap may only turn us, as at a door, so a second is tried before giving up."""
        before = self._ramPos()
        if before is None:
            return False
        for _attempt in range(2):
            self._tap(hop['press'])
            self.facing = hop['press']
            if self._awaitHop(before):
                return True
        return False

    def _awaitHop(self, before):
        """True once the player is more than a step from ``before``: RAM shows the step onto a pad first, and the
        landing only after the fade, so a position that merely changed is not yet a warp."""
        if self._awaitChange(before, WARP_ENTRY) == before:
            return False
        expired = gametime.deadline(self.client, DOOR_WAIT)
        while not expired():
            now = self._ramPos()  # None mid-fade: keep waiting
            if now is not None and (now[:2] != before[:2] or abs(now[2] - before[2]) + abs(now[3] - before[3]) > 1):
                self._settleAfterWarp()
                self.facing = None   # the game picks our facing on arrival
                return True
            time.sleep(SETTLE_DELAY)
        return False

    def _awaitDoor(self, before):
        """True once a door the taps walked us onto changes the map. A player
        who never moved missed: that is a real miss, not a door."""
        expired = gametime.deadline(self.client, DOOR_WAIT)
        while not expired():
            now = self._ramPos()  # None mid-fade: keep waiting
            if now == before:
                return False
            if now is not None and now[:2] != before[:2]:
                self._settleAfterWarp()
                self.facing = None   # the game picks our facing on arrival
                return True
            time.sleep(SETTLE_DELAY)
        return False

    def _settleAfterWarp(self):
        """Wait out the arrival before anything else presses a button.

        The map id flips at the *start* of the transition, not the end: the
        fade is still running, and coming off stairs or out of a door the game
        walks the avatar clear of the threshold itself. Taps sent into that are
        swallowed or land on the far side of it, which is how a walk that has
        just gone downstairs turns around and goes straight back up.
        """
        expired = gametime.deadline(self.client, WARP_SETTLE)
        last, still = self._ramPos(), gametime.deadline(self.client, WARP_STILL)
        while not expired():
            time.sleep(SETTLE_DELAY)
            pos = self._ramPos()
            if pos is None or pos != last:
                last, still = pos, gametime.deadline(self.client, WARP_STILL)
            elif still():
                break
        # an arrival that starts a scene keeps the lock: that is the next report's to show
        held = gametime.deadline(self.client, WARP_LOCK)
        while self.controlsLocked() and not held():
            time.sleep(SETTLE_DELAY)

    def _warpCandidates(self, mapName, tile):
        """Directions worth trying to cross a threshold, most likely first.

        Off the edge of the map first (route boundaries), then into solid tiles
        (doorways and stair treads, both painted blocked because you can't
        stand on them). A neighbouring tile you could simply walk onto is not a
        warp, so it is never tried - stepping there would only wander us off
        the threshold and undo the approach.
        """
        info = self.pf.tileData.get(mapName)
        offGrid, solid = [], []
        for direction, (dc, dr) in STEP_DELTA.items():
            col, row = tile[0] + dc, tile[1] + dr
            if info is None:
                solid.append(direction)
                continue
            if not (0 <= row < info['heightTiles'] and 0 <= col < info['widthTiles']):
                offGrid.append(direction)
            elif info['tiles'][row][col] == BLOCKED:
                solid.append(direction)
        return offGrid + solid

    def _face(self, direction):
        """Turn to face `direction` without leaving the current tile.

        A TURN_FRAMES tap only turns when we face another way; facing it already,
        any tap walks, so RAM decides whether to tap. True when we end where we
        started, facing `direction`. With only the guess, a walk is undone.
        """
        state = self._positionState()
        if self._facingNow(state) == direction:
            self.facing = direction
            return True
        before = self._ramPos(state)
        self._tap(direction, TURN_FRAMES)
        self.facing = direction
        # A walk commits RAM to the next tile a few frames after the press, so
        # read once the hold is long over. Reading straight after the tap saw
        # the old tile and called a walk a turn.
        gametime.sleep(self.client, STEP_ANIMATION)
        if before is None:
            return True
        ahead = self._ramPos()
        if ahead == before:
            return self._facingNow() == direction

        # The guess was wrong and the tap walked us forward. Let the step end
        # (a tap inside it joins the walk), walk back with a full tap, which
        # turns and walks, then turn to the target.
        gametime.sleep(self.client, STEP_ANIMATION)
        self._tap(OPPOSITE[direction])
        self._awaitChange(ahead, STEP_SETTLE)
        gametime.sleep(self.client, STEP_ANIMATION)
        self._tap(direction, TURN_FRAMES)
        gametime.sleep(self.client, STEP_ANIMATION)
        return self._ramPos() == before and self._facingNow() == direction

    # ── high-level goals ──────────────────────────────────────────────────
    def goTo(self, landmarkId, maxSteps=400):
        return self._run(lambda m, t, caps: self.pf.planToLandmark(
            landmarkId, m, t, capabilities=caps, warpStack=self.warpStack),
            f"go to {landmarkId}", maxSteps)

    def goHeal(self, maxSteps=400):
        """Walk to the nearest healer, talk them through, and check it took.

        Arriving is not the goal here any more than it is for `catch`. The A
        press that _run does on arrival only *opens* the conversation - Mom and
        the nurses take several pages around the healing itself - so a walk that
        stopped there would report success having done nothing but say hello,
        which is exactly what it used to do.
        """
        def onArrive(plan, mapName, tile, steps):
            presses, ending = self._converse()
            state = self._gameState()
            party = (state or {}).get('party') or []
            hurt = [p for p in party if p.get('hp', 0) < p.get('max_hp', 0)
                    or p.get('status', 'OK') != 'OK']

            if not party:
                return self._result(
                    "arrived", "heal at nearest Pokemon Center", steps,
                    f"talked to the healer ({presses} press(es)) but couldn't "
                    f"read the party back to check")
            if not hurt:
                return self._result(
                    "healed", "heal at nearest Pokemon Center", steps,
                    f"party is at full health ({len(party)} Pokemon)")

            names = ", ".join(f"{p.get('nickname')} "
                              f"{p.get('hp')}/{p.get('max_hp')}" for p in hurt)
            if ending == 'battle':
                reason = "a battle started before the healing finished"
            elif ending == 'budget':
                reason = (f"the conversation was still going after {presses} "
                          f"A presses - press A yourself to finish it")
            else:
                reason = (f"the conversation ended after {presses} A press(es) "
                          f"without healing - this healer may want an answer to "
                          f"a question, or may not heal at all")
            return self._result("not_healed", "heal at nearest Pokemon Center",
                                steps, f"{reason}. Still hurt: {names}")

        return self._run(lambda m, t, caps: self.pf.planToObjectCategory(
            'pokemon_center', m, t, capabilities=caps, warpStack=self.warpStack),
            "heal at nearest Pokemon Center", maxSteps, onArrive=onArrive)

    def goCatch(self, species, maxSteps=400, rerollLimit=REROLL_LIMIT):
        """Walk to where `species` lives, then pace until something appears.

        Arriving isn't the goal here - encountering is - so this doesn't stop at
        the edge of the grass the way the other goals stop at their target.
        """
        def onArrive(plan, mapName, tile, steps):
            encounter = plan.get('encounter')
            if not encounter:
                return None   # nothing to pace on; _run reports plain arrival
            status, reason, paced = self._wander(encounter, rerollLimit)
            return self._result(status, f"catch {species}", steps + paced, reason)

        return self._run(lambda m, t, caps: self.pf.planToCatch(
            species, m, t, capabilities=caps, warpStack=self.warpStack),
            f"catch {species}", maxSteps, onArrive=onArrive)

    def goTrain(self, maxSteps=400, rerollLimit=REROLL_LIMIT):
        """Walk to the nearest encounter terrain and pace until something appears.

        goCatch without the species: same walk, same pacing, same "encountered"
        result - the difference is only in what the caller meant by it, and that
        difference matters enough upstream to be worth its own verb.
        """
        def onArrive(plan, mapName, tile, steps):
            encounter = plan.get('encounter')
            if not encounter:
                return None
            status, reason, paced = self._wander(encounter, rerollLimit)
            return self._result(status, "train", steps + paced, reason)

        return self._run(lambda m, t, caps: self.pf.planToTrain(
            m, t, capabilities=caps, warpStack=self.warpStack),
            "train", maxSteps, onArrive=onArrive)

    def _wander(self, encounter, limit):
        """Pace back and forth over encounter terrain until a wild appears.

        Returns (status, reason, steps).  Prefers to keep walking the same
        direction: a direction change costs an extra tap for the turn (see
        _step), so a straight run is cheaper per roll than a two-tile shuffle,
        and reversing only when the run ends falls out of that for free.
        """
        method, targetMap = encounter['method'], encounter['map']
        steps = 0
        lastDir = None
        blockedDirs = set()

        while steps < limit:
            fix, state = self.observe()
            if state and state.get('in_battle'):
                return ('encountered', (f"wild encounter after {steps} step(s) "
                                       f"in {method}"), steps)
            if fix is None:
                return ('interrupted',
                        ("lost track of player while pacing (dialog or unknown "
                        "screen) - operator should resolve"), steps)

            mapName, tile = fix['mapName'], tuple(fix['tile'])
            if mapName != targetMap:
                # Walked off the map - an unmarked exit under the terrain we
                # were pacing on. Report it rather than wander a new map.
                return ('drifted', (f"left {targetMap} onto {mapName} while "
                                   f"pacing; {targetMap} likely has an unpainted "
                                   f"warp among its {method} tiles"), steps)

            moves = self.pf.encounterMoves(mapName, tile, method)
            if not moves:
                return ('stuck', (f"{mapName} {tile} has no adjacent {method} "
                                 f"tile to step to"), steps)

            choices = [d for d in moves if d not in blockedDirs] or moves
            direction = lastDir if lastDir in choices else choices[0]
            outcome = self._step(direction)
            steps += 1
            if outcome == 'blocked':
                blockedDirs.add(direction)
                lastDir = None
            else:
                blockedDirs.clear()
                lastDir = direction

        return ('no_encounter', (f"paced {steps} step(s) over {method} without an "
                                f"encounter"), steps)

    def collect(self, itemName, maxSteps=400):
        return self._run(lambda m, t, caps: self.pf.planToItem(
            itemName, m, t, capabilities=caps, warpStack=self.warpStack,
            collected=self.collectedItems),
            f"collect {itemName}", maxSteps)

    def goToTile(self, targetMap, targetTile, interact=False, label=None,
                 maxSteps=400):
        """Walk to an explicit map + tile (what the interactive menu dispatches)."""
        targetTile = tuple(targetTile)
        return self._run(lambda m, t, caps: self.pf.planToTile(
            m, t, targetMap, targetTile, capabilities=caps,
            warpStack=self.warpStack, interact=interact),
            label or f"go to {targetMap} {targetTile}", maxSteps)

    # ── destination survey ────────────────────────────────────────────────
    def nearby(self, fix=None, gameState=None, quiet=True):
        """Rank every known destination by walking distance from where we stand.

        Returns a list of dicts sorted by step count, reachable ones first:
            {kind, category, name, map, tile, interact, steps, found, reason}
        The tile data is small enough that planning to every candidate outright
        is cheaper than any cleverness about which ones are plausibly close.

        Unreachable candidates are expected here (a survey asks about places we
        can't get to yet), so `quiet` swallows the planner's per-failure logging
        - the reason survives on each entry either way.

        Trainers already beaten are left out entirely: there is nothing more to
        do with them, and on a route they would otherwise be most of the list.
        """
        if fix is None:
            fix, _state = self.observe()
        if fix is None:
            return []
        curMap, curTile = fix['mapName'], tuple(fix['tile'])
        # Capabilities need the bag, so this one wants the full state.
        caps = self.inferCapabilities(
            gameState if gameState is not None else self._gameState())

        beaten = self.standingTrainers() if self.pf.objectTrainers else None
        candidates = []
        for category, entries in self.pf.objectIndex.items():
            interact = category not in WALK_THROUGH_OBJECT_CATEGORIES
            for (m, c, r, name) in entries:
                # Any id counts: one NPC can carry several (the Elite Four's
                # rematch teams, a rival whose team depends on your starter).
                ids = self.pf.objectTrainers.get((m, c, r))
                if beaten and ids and any(t in beaten for t in ids):
                    continue
                candidates.append(('object', category, name, m, (c, r), interact))
        for itemName, entries in self.pf.itemIndex.items():
            for (m, c, r) in entries:
                if (m, c, r) in self.collectedItems:
                    continue
                candidates.append(('item', 'item', itemName, m, (c, r), True))

        results = []
        sink = io.StringIO()
        for (kind, category, name, m, tile, interact) in candidates:
            with (contextlib.redirect_stdout(sink) if quiet
                  else contextlib.nullcontext()):
                plan = self.pf.planToTile(curMap, curTile, m, tile,
                                          capabilities=caps,
                                          warpStack=self.warpStack,
                                          interact=interact)
            results.append({
                'kind': kind, 'category': category, 'name': name,
                'map': m, 'tile': tile, 'interact': interact,
                'found': plan['found'],
                'steps': self.pf.surveySteps(plan) if plan['found'] else None,
                'reason': plan['reason'],
            })
        results.sort(key=lambda e: (not e['found'], e['steps'] if e['found'] else 0,
                                    e['name'].lower()))
        return results

    def species(self):
        """Species tagged in grass patches, for the interactive catch menu."""
        return sorted(self.pf.speciesIndex.keys())

    # ── the verify / replan loop ──────────────────────────────────────────
    def _run(self, planFn, description, maxSteps, onArrive=None):
        """Walk the plan one verified step at a time, replanning after each.

        Tiles that ``occupied`` reports are routed round while the walk lasts.

        ``onArrive`` lets a goal keep working after it reaches its target -
        goCatch uses it to pace for an encounter. It is called with
        (plan, mapName, tile, steps) and may return a result dict to finish
        with, or None to fall through to the plain "arrived" result.
        """
        try:
            result = self._walk(planFn, description, maxSteps, onArrive)
        finally:
            self.pf.avoid = {}
        if (result['status'] not in ('arrived', 'encountered') and result['reason'] != "in battle"
                and self._battleStarting()):
            return self._result("interrupted", description, result['steps'], "in battle")
        return result

    def _battleStarting(self):
        """A step that starts an encounter fails the walk's next look before the battle is up: the swirl holds
        the controls like a text box does, but draws none."""
        if not self.controlsLocked():
            return False
        expired = gametime.deadline(self.client, BATTLE_SWIRL)
        while not (self._positionState() or {}).get('in_battle'):
            if expired() or not self.controlsLocked() or dialog.boxState(self.client):
                return False
            time.sleep(SETTLE_DELAY)
        return True

    def _walk(self, planFn, description, maxSteps, onArrive):
        steps = 0
        blocked = 0
        refused = None  # the last step refused once, retried before it is learned
        pushFails = turnFails = 0
        stepFrom = None  # the RAM position the last step left, while that step is what brought us here
        # Field-move capabilities come from the bag, which POSITION doesn't
        # carry and which can't change while we're walking, so pay for the full
        # GAME_STATE once here instead of on every step.
        caps = self.inferCapabilities(self._gameState())
        while steps < maxSteps:
            fix, state = self.observe()
            if fix is None:
                return self._result("interrupted", description, steps,
                                    "in battle" if state and state.get('in_battle')
                                    else "lost track of player (dialog or unknown "
                                    "screen) - operator should resolve")
            curMap, curTile = fix['mapName'], tuple(fix['tile'])
            self._forgetLearned(curMap)

            ram = self._ramPos(state)
            crowd, shift = set(), (0, 0)
            if ram:
                shift = (curTile[0] - ram[2], curTile[1] - ram[3])
                # objects the walk can clear are planned through like the grid's, not routed round like people
                clearable = set()
                if 'cut' in caps:
                    clearable.add(CUT_TREE)
                if 'rocksmash' in caps:
                    clearable.add(SMASH_ROCK)
                passable = {p.tile for p in npcs.read(self.client, ram) if p.gfx in clearable}
                # nor a ball, which the plan crosses only where a pickup clears it (_itemAhead)
                balls = {p.tile for p in npcs.read(self.client, ram) if p.gfx == rommaps.ITEM_BALL}
                crowd = {(x + shift[0], y + shift[1]) for x, y in self.occupied(ram) - passable - balls}
            self.pf.avoid = {curMap: crowd}
            plan = None
            if 'strength' in caps and ram:
                outcome = self._boulderPlan(planFn, curMap, curTile, ram, caps, crowd)
                if outcome == 'pushed':
                    steps += 1
                    pushFails = blocked = 0
                    continue
                if outcome == 'unmoved':
                    pushFails += 1
                    if pushFails >= PUSH_TRIES:
                        return self._result("stuck", description, steps, f"a boulder on {curMap} did not move when pushed")
                    continue
                if outcome == 'no_route':
                    return self._result("no_route", description, steps,
                                        f"no order of boulder pushes from where the boulders are now on {curMap} opens a way there. "
                                        f"A boulder you pushed returns to its start once you leave the floor")
                plan = outcome
            if plan is None:
                plan = planFn(curMap, curTile, caps)
            if not plan['found'] and crowd:
                # No way round them: if the bare map has one, they are the wall.
                self.pf.avoid = {}
                bare = planFn(curMap, curTile, caps)
                if bare['found']:
                    blocked += 1
                    if blocked >= BLOCKED_LIMIT:
                        hit = self._peopleOnPath(bare, curMap, crowd)
                        there = {(x - shift[0], y - shift[1]) for x, y in hit}
                        blockers = [p for p in npcs.read(self.client, ram) if {p.tile, p.prev} & there]
                        return self._result("stuck", description, steps, self._crowdedText(blockers, hit, shift))
                    gametime.sleep(self.client, PEOPLE_WAIT)
                    continue
            if not plan['found']:
                return self._result("no_route", description, steps, plan['reason'])

            # A lift's doors lead to the floor its panel last set: pick ours there first
            lift = self._liftAhead(plan, curMap)
            if lift and not self._liftSet(lift):
                plan = self._panelPlan(curMap, curTile, lift, caps)
                if plan is None:
                    return self._result("no_route", description, steps, f"no way to the lift's panel on {curMap}")
                if not plan['directions']:
                    if not self._face(plan['interact']['face']):
                        continue
                    steps += 1
                    if lift['type'] == 'ferry':
                        if not self._sail(lift):
                            return self._result("stuck", description, steps,
                                                f"the sailor on {curMap} did not sail it to {lift['toMap']}")
                    elif not self._ride(lift, curMap):
                        return self._result("stuck", description, steps,
                                            f"the lift's panel on {curMap} did not send it to {lift['toMap']}")
                    continue

            # Standing on a threshold: the next waypoint is on another map, and
            # any directions after it belong to *that* map. Walking them here is
            # the pacing bug - cross first, then re-observe and replan. This is
            # checked before arrival, because a goal one tile the other side of
            # a door leaves no directions at all, and reporting that as "we're
            # there" is how the walk loop ends up parked on a doormat.
            path = plan.get('path') or []
            hop = self.pf.hopFrom(path)
            if hop:
                if self._enterHop(hop):
                    steps += 1
                    blocked = 0
                    stepFrom = None
                    continue
                if self._boxUp():
                    return self._result("interrupted", description, steps, BOX_STOP)
                return self._result(
                    "stuck", description, steps,
                    f"standing on {curMap} {curTile}, which the route says is a warp to {tuple(hop['toTile'])}, "
                    f"but pressing {hop['press']} did not take us there")
            if len(path) >= 2 and path[1][0] != curMap:
                if self._enterWarp(curMap, curTile, path[1][0]):
                    steps += 1
                    blocked = 0
                    stepFrom = None
                    continue
                return self._result(
                    "stuck", description, steps,
                    f"standing on {curMap} {curTile}, which the route says "
                    f"opens onto {path[1][0]}, but no direction triggered the "
                    f"change. The connection's tile is probably a step short of "
                    f"the real doorway.")

            if not plan['directions']:
                # Arrived. Interact if the target requires it.
                pressed = False
                if plan.get('interact'):
                    if not self._face(plan['interact']['face']):
                        # A trainer who saw the last step holds the turn, and no replan frees it.
                        if self._boxNow():
                            return self._result("interrupted", description, steps, BOX_STOP)
                        turnFails += 1
                        if turnFails >= PUSH_TRIES:
                            return self._result("stuck", description, steps, f"could not turn to face it on {curMap}")
                        # Turning knocked us off the approach tile and we
                        # couldn't get back (ledge?) - replan from where we are.
                        continue
                    # The game reads a sign faced Up or Down while the pad is
                    # held, so the turn or the last step may have opened it:
                    # an A then closes it unread.
                    if not self._boxNow():
                        self._tap(plan['interact'].get('press', 'A'))
                    pressed = True
                    if plan['target'].get('map') == curMap:
                        self._markCollectedIfItem(plan)
                if onArrive is not None:
                    outcome = onArrive(plan, curMap, curTile, steps)
                    if outcome is not None:
                        return outcome
                # One press opens a conversation; it rarely finishes one. Saying
                # only "reached target" invites the caller to treat talking to
                # someone as done business and walk away mid-sentence - which is
                # how a trip to the healer ended in a hello and nothing else.
                if pressed:
                    return self._result(
                        "arrived", description, steps,
                        "reached target and pressed A. If a text box opened, "
                        "keep pressing A until it is gone - the conversation is "
                        "not finished yet")
                if stepFrom and rommaps.need().firesOnStep(curMap, curTile) and self._awaitDoor(stepFrom):
                    led = (self.locate() or {}).get('mapName', 'another map')
                    return self._result("stuck", description, steps,
                                        f"the warp at {curMap} {curTile} fired and led to {led}, so the walk did not stay there")
                return self._result("arrived", description, steps, "reached target")

            # Take exactly one step, then let the next pass re-observe.
            outcome = self._step(plan['directions'][0])
            steps += 1
            stepFrom = ram if outcome == 'moved' else None
            if outcome == 'moved' and self._slides(curMap, curTile, plan['directions'][0]):
                self._awaitRest()
            if outcome == 'blocked':
                # a plan crosses a cut tree only with 'cut' in caps; the grid may say ground for one that grew
                # back after a map load in this walk, so the object ahead decides
                if 'cut' in caps and self._cutAhead(plan['directions'][0]):
                    blocked = 0
                    continue
                if 'rocksmash' in caps and self._smashAhead(plan['directions'][0]):
                    blocked = 0
                    continue
                if 'waterfall' in caps and self._waterfallAhead(plan['directions'][0]):
                    blocked = 0
                    continue
                if ram and self._itemAhead(curMap, curTile, plan['directions'][0], ram):
                    blocked = 0
                    continue
                # walking off the water onto land needs nothing: the game drops the player off on the step
                if 'surf' in caps and self._surfAhead(plan['directions'][0]):
                    blocked = 0
                    continue
                if self._leaveSafari(curMap):
                    blocked = 0
                    continue
                blocked += 1
                if self._boxUp():
                    return self._result("interrupted", description, steps,
                                        BOX_STOP)
                there = ram and self._occupiedAhead(ram, plan['directions'][0])
                # a tap the game swallows once, like the first out of a door, reads as a wall, and one false wall
                # can cut a map in two: only a refusal on the retry is learned
                if not there and refused != (curMap, curTile, plan['directions'][0]):
                    refused = (curMap, curTile, plan['directions'][0])
                    blocked -= 1
                    continue
                if blocked >= BLOCKED_LIMIT:
                    if there:
                        return self._result(
                            "stuck", description, steps,
                            self._standing(self._expectedTile(curTile, plan['directions'][0]),
                                           npcs.ahead(npcs.read(self.client, ram), ram, plan['directions'][0])))
                    return {**self._result(
                        "stuck", description, steps,
                        f"blocked {blocked}x heading {plan['directions'][0]} from "
                        f"{curMap} {curTile}"), "refused": (curMap, tuple(curTile), plan['directions'][0])}
                if not there:
                    self._learnStep(curMap, curTile, plan['directions'][0])
                # The next plan starts from fresh people and, after a bump, a
                # fresh idea of where the walls are.
                continue
            blocked = 0
        return self._result("gave_up", description, steps, "exceeded step budget")

    def _boulderPlan(self, planFn, curMap, curTile, ram, caps, crowd):
        """On a map with Strength boulders: 'pushed' after one push, 'unmoved' when the boulder stayed put,
        'no_route', a plan to the next push or to the next map of boulders.route's first leg, or None to plan as
        usual. Boulders and shut switch tiles are added to the avoided tiles either way."""
        maps = rommaps.load()
        if maps is None or curMap not in maps.boulders or self.client is None:
            return None
        shift = (curTile[0] - ram[2], curTile[1] - ram[3])
        try:
            raw = self.client.read_range(npcs.ADDR, npcs.SLOT * npcs.COUNT)
            flags = [f for e in maps.boulders.values() for _, _, hide, _, reveal in e for f in (hide, reveal) if f]
            hidden = {int(f, 16) for f in self.client.flags(min(flags), max(flags))['set']}
        except (MGBAError, ValueError, OSError):
            return None
        # a boulder off screen is not in the object table: it stands where it started, as far as can be read
        live = {p.localId: (p.tile[0] + shift[0], p.tile[1] + shift[1])
                for p in npcs.parse(raw, ram[0], ram[1]) if p.gfx == rommaps.BOULDER}
        stones = tuple(live.get(localId) or (None if hide in hidden else tile)
                       for localId, tile, hide, _, _ in maps.boulders[curMap])
        puzzle = maps.puzzle(self.pf, curMap)
        walls = {t for t in stones if t} | boulders.shutTiles(puzzle, stones)
        self.pf.avoid = {curMap: crowd - walls}
        whole = planFn(curMap, curTile, caps)
        self.pf.avoid = {curMap: crowd | walls}
        if not whole['found']:
            return None
        target = (whole['path'][-1][0], tuple(whole['path'][-1][1:]))
        if (curMap, stones, target) not in self._legs:
            # route plans the way back in too, over this floor as it starts again: tiles avoided now are not there then
            self.pf.avoid = {}
            legs = boulders.route(maps, self.pf, (curMap, curTile), stones, target, hidden, caps)
            self.pf.avoid = {curMap: crowd | walls}
            if legs is None:
                # route walks dry floor only, so a way over water (or any way no push opens) is the plain plan's.
                # Cached like a leg, or every step of that walk would search the puzzles again.
                self.pf.avoid = {curMap: walls}
                free = planFn(curMap, curTile, caps)['found']
                self.pf.avoid = {curMap: crowd | walls}
                if not free:
                    return 'no_route'
                self._legs[curMap, stones, target] = [], None
            else:
                _, pushes, _, after = legs[0]
                self._legs, now = {}, list(stones)
                for k, (stand, direction, i) in enumerate(pushes):
                    self._legs[curMap, tuple(now), target] = pushes[k:], after
                    dx, dy = STEP_DELTA[direction]
                    to = (now[i][0] + dx, now[i][1] + dy)
                    now[i] = None if to in puzzle.holes else to
                self._legs[curMap, tuple(now), target] = [], after
        pushes, after = self._legs[curMap, stones, target]
        if pushes:
            stand, direction, i = pushes[0]
            if curTile == stand:
                return 'pushed' if self._push(direction, maps.boulders[curMap][i][0], ram) else 'unmoved'
            return self.pf.planToTile(curMap, curTile, curMap, stand, capabilities=caps)
        if after:
            return self.pf.planToTile(curMap, curTile, after[0], after[1], capabilities=caps, warpStack=self.warpStack)
        return None

    def _push(self, direction, localId, ram):
        """Push the boulder one step toward direction (pokefirered EventScript_StrengthBoulder, TryPushBoulder):
        Strength first if a warp has turned it off (A, YES, and its page), then a walk into the boulder, which moves
        it while the player stays. True once it has moved or fallen through a hole."""
        client = self.client
        if client is None or not self._face(direction):
            return False
        expired = gametime.deadline(client, STRENGTH_TIME)
        if not client.flags(STRENGTH_ON, STRENGTH_ON)['set']:
            self._tap('A')
            while not expired() and not client.flags(STRENGTH_ON, STRENGTH_ON)['set']:
                menu = self._menu()
                if menu and menu['lines'] == YES_NO and menu['cursor'] != 0:
                    self._tap('Up')
                elif self._boxNow():
                    self._tap('A')  # the cursor opens on YES, and every page here is the boulder's
                gametime.sleep(self.client, CONVERSE_SETTLE)
            self._converse()  # "...made it possible to move boulders around!", or "may be able to push it" alone
        where = lambda: next((p.tile for p in npcs.read(self.client, ram) if p.localId == localId), None)
        before = where()
        self._tap(direction)
        expired = gametime.deadline(self.client, PUSH_TIME)
        while not expired() and where() == before:
            gametime.sleep(self.client, SETTLE_DELAY)
        moved = where() != before
        while not expired() and self.controlsLocked():  # a floor switch's script holds the player a moment
            gametime.sleep(self.client, SETTLE_DELAY)
        return moved

    def _cutAhead(self, direction):
        """Cut the tree one step toward direction, if one stands there (pokefirered EventScript_CutTree): A
        through its two pages, YES, "used CUT!", and the tree goes. True once it is gone."""
        ram = self._ramPos()
        tree = ram and npcs.ahead(npcs.read(self.client, ram), ram, direction)
        if not tree or tree.gfx != CUT_TREE:
            return False
        self._tap('A')
        expired = gametime.deadline(self.client, CUT_TIME)
        while not expired():
            if not any(p.localId == tree.localId for p in npcs.read(self.client, ram)):
                return True
            menu = self._menu()
            if menu and menu['lines'] == YES_NO and menu['cursor'] != 0:
                self._tap('Up')
            elif self._boxNow():
                self._tap('A')  # the cursor opens on YES, and every page here is the tree's
            gametime.sleep(self.client, CONVERSE_SETTLE)
        self._converse()  # "This tree looks like it can be CUT down!" alone: nobody here can
        return False

    def _smashAhead(self, direction):
        """Smash the rock one step toward direction (pokefirered EventScript_RockSmash): A, YES, "used ROCK SMASH!",
        then it goes. A wild fight may follow, so stop before pressing A on that fight's menu."""
        ram = self._ramPos()
        rock = ram and npcs.ahead(npcs.read(self.client, ram), ram, direction)
        if not rock or rock.gfx != SMASH_ROCK:
            return False
        self._tap('A')
        expired = gametime.deadline(self.client, SMASH_TIME)
        while not expired():
            if (self._positionState() or {}).get('in_battle'):
                return True  # the walk's next observe stops on the wild fight
            if not any(p.localId == rock.localId for p in npcs.read(self.client, ram)):
                while not expired() and self.controlsLocked() and not (self._positionState() or {}).get('in_battle'):
                    gametime.sleep(self.client, SETTLE_DELAY)
                return True
            menu = self._menu()
            if menu and menu['lines'] == YES_NO and menu['cursor'] != 0:
                self._tap('Up')
            elif self._boxNow():
                self._tap('A')  # the cursor opens on YES, and every page here is the rock's
            gametime.sleep(self.client, CONVERSE_SETTLE)
        self._converse()  # "This rock looks like it could be smashed..." alone: nobody here can
        return False

    def _leaveSafari(self, curMap):
        """Answer YES at the Safari gate's "leave early?": a walk only comes into the gate from the Safari on its way
        out. The model answered NO for a `goto Fuchsia City`, and the game walked it back in (run turn 14026). True
        once the game has let the player go outside."""
        if not curMap.endswith(SAFARI_GATE) or self._safariScene() != SAFARI_INSIDE:
            return False
        expired = gametime.deadline(self.client, LEAVE_SAFARI_TIME)
        while not expired():
            if self._safariScene() != SAFARI_INSIDE and not self.controlsLocked():
                return True
            menu = self._menu()
            if menu and menu['lines'] == YES_NO:
                self._tap('Up' if menu['cursor'] else 'A')  # the walk's own step may have put the cursor on NO
            elif dialog.boxState(self.client) in ('waiting', 'shown'):  # its last page waits for A in the script
                self._tap('A')
            gametime.sleep(self.client, CONVERSE_SETTLE)
        return False

    def _safariScene(self):
        if self.client is None:
            return 0
        saveBlock = int.from_bytes(self.client.peek(SAVE_BLOCK1_PTR, 4), 'little')
        return int.from_bytes(self.client.peek(saveBlock + rommaps.VARS_AT + 2 * (SAFARI_SCENE_VAR - 0x4000), 2), 'little')

    def _itemAhead(self, curMap, curTile, direction, ram):
        """Pick up the item ball one step toward direction, if the plan crosses one there (pokefirered
        Std_FindItem): A, "found X", "put X in the POCKET", and the ball goes. True once it is gone and its text
        too. A full pocket leaves it, and the step counts as refused. ram: the refused step left the player there."""
        ahead = self._expectedTile(curTile, direction)
        ball = npcs.ahead(npcs.read(self.client, ram), ram, direction)
        if not ball or ball.gfx != rommaps.ITEM_BALL or ahead not in ballsOf(self.pf.tileData.get(curMap, {})):
            return False
        self._tap('A')
        expired = gametime.deadline(self.client, PICKUP_TIME)
        while not expired():
            boxed = self._boxNow()
            if not boxed and not any(p.localId == ball.localId for p in npcs.read(self.client, ram)):
                self.collectedItems.add((curMap, *ahead))
                return True
            if boxed:
                self._tap('A')
            gametime.sleep(self.client, CONVERSE_SETTLE)
        self._converse()
        return False

    def _surfAhead(self, direction):
        """Get on the water one step toward direction, if water is there (pokefirered EventScript_UseSurf): A, YES
        to "Would you like to SURF?", "used SURF!", and the player hops onto it. True once they stand on it."""
        ram = self._ramPos()
        if not ram or tiles.kindAhead(ram, direction) != tiles.WATER:
            return False
        dx, dy = STEP_DELTA[direction]
        water = (ram[0], ram[1], ram[2] + dx, ram[3] + dy)
        self._tap('A')
        expired = gametime.deadline(self.client, SURF_TIME)
        while not expired():
            if self._ramPos() == water:
                return True
            menu = self._menu()
            if menu and menu['lines'] == YES_NO and menu['cursor'] != 0:
                self._tap('Up')
            elif self._boxNow():
                self._tap('A')  # the cursor opens on YES, and every page here is Surf's
            gametime.sleep(self.client, CONVERSE_SETTLE)
        self._converse()
        return False

    def _waterfallAhead(self, direction):
        """Climb the waterfall one step toward direction (pokefirered EventScript_Waterfall): only while surfing
        north, A, YES, and the game carries the player up the whole run. True once they stand above it."""
        if direction != 'Up':
            return False
        ram = self._ramPos()
        if not ram or tiles.kindAhead(ram, direction) != tiles.WATERFALL:
            return False
        self._tap('A')
        expired = gametime.deadline(self.client, WATERFALL_TIME)
        while not expired():
            pos = self._ramPos()
            if (pos and pos[3] < ram[3] and not self.controlsLocked()
                    and tiles.kindAhead(pos, 'Down') == tiles.WATERFALL):
                return True
            menu = self._menu()
            if menu and menu['lines'] == YES_NO and menu['cursor'] != 0:
                self._tap('Up')
            elif self._boxNow():
                self._tap('A')  # the cursor opens on YES, and every page here is the falls'
            gametime.sleep(self.client, CONVERSE_SETTLE)
        self._converse()
        return False

    def _menu(self):
        try:
            return menus.read(self.client)
        except (MGBAError, ValueError, IndexError, struct.error):
            return None

    def _learnStep(self, mapName, tile, direction):
        """Add a step the game refused, with no box up and nobody ahead, to the map's
        blockedSteps, so the next plan goes round it instead of into it again. It
        lasts until we leave the map: a misread (someone the object table missed,
        a scripted block) must not shut a way for good."""
        info = self.pf.tileData.get(mapName)
        step = [tile[0], tile[1], direction]
        if info is None or step in info.get('blockedSteps', []):
            return
        self._forgetLearned(mapName)
        info.setdefault('blockedSteps', []).append(step)
        self._learned[1].append(step)
        self._learned = (mapName, self._learned[1])
        self.pf._reachCache.clear()
        print(f"Navigator: learned a refused step on {mapName} {tuple(tile)} going "
              f"{direction}; the map data says it is open")

    def _forgetLearned(self, curMap):
        """Drop the steps learned on another map than curMap."""
        mapName, steps = self._learned
        if mapName is None or mapName == curMap:
            return
        kept = self.pf.tileData.get(mapName, {}).get('blockedSteps', [])
        for step in steps:
            if step in kept:
                kept.remove(step)
        self._learned = (None, [])
        self.pf._reachCache.clear()

    def _crowdedText(self, blockers, hit, shift):
        """Why a walk stopped for what stands on its path: people to talk to, things (a boulder, a ball) to check."""
        things = [p for p in blockers if npcs.isThing(p)]
        folks = [p for p in blockers if not npcs.isThing(p)]
        thingTiles = {(p.tile[0] + shift[0], p.tile[1] + shift[1]) for p in things}
        tiles = lambda ts: ", ".join(str(t) for t in sorted(ts))
        parts = []
        if folks or not things:
            still = self._stay(folks if folks else blockers)
            parts.append((CROWDED_STILL if still else CROWDED).format(tiles=tiles(set(hit) - thingTiles or hit)))
        if things:
            what = ", ".join(sorted({npcs.THINGS[p.gfx] for p in things}))
            parts.append(THINGS_IN_WAY.format(what=what[0].upper() + what[1:], tiles=tiles(thingTiles)))
        return ". ".join(parts)

    def _peopleOnPath(self, plan, curMap, crowd):
        """The occupied tiles a plan walks through, or all of them if none."""
        hit = {(c, r) for m, c, r in plan.get('path') or [] if m == curMap and (c, r) in crowd}
        return hit or crowd

    def occupied(self, ram):
        """RAM tiles of the people on screen, where they stand and where they came from;
        ram is the RAM position (bank, number, x, y)."""
        return {t for p in npcs.read(self.client, ram) for t in (p.tile, p.prev)}

    def _occupiedAhead(self, ram, direction):
        """Does something stand on the RAM tile one step from ram toward direction?"""
        if not ram:
            return False
        dx, dy = STEP_DELTA[direction]
        return (ram[2] + dx, ram[3] + dy) in self.occupied(ram)

    def blockedBy(self, direction):
        """What a refused step ran into: an open text box, a person, or what the ROM says the tile is."""
        if self._boxUp():
            return "stopped: " + BOX_STOP
        ram = self._ramPos()
        fix = self.locate()
        if ram and fix and self._occupiedAhead(ram, direction):
            people = npcs.read(self.client, ram)
            who = npcs.ahead(people, ram, direction)
            said = self._standing(self._expectedTile(tuple(fix["tile"]), direction), who)
            if who:
                name = npcs.names(self, people, ram, fix)[who.localId]
                if who.gfx == rommaps.BOULDER and (stuck := self._boulderStuck(people, ram, who, direction)):
                    said = f"{name} at {who.tile} did not move ({stuck}). {BOULDER_STAYS}"
                else:
                    said = (f"{name} is in the way at {who.tile}: check it with A or go around" if npcs.isThing(who)
                            else said.replace("someone", name, 1))
            return "stopped: " + said
        return (ram and tiles.blockedBy(ram, direction)) or "hit something solid"

    @staticmethod
    def _boulderStuck(people, ram, boulder, direction):
        """Why a push moved the boulder nowhere, as the screen shows it: what its next tile holds, else None."""
        dx, dy = STEP_DELTA[direction]
        beyond = (boulder.tile[0] + dx, boulder.tile[1] + dy)
        if any(p.tile == beyond for p in people if p is not boulder):
            return f"something stands at {beyond}, beyond it"
        why = tiles.blockedBy((ram[0], ram[1], *boulder.tile), direction)
        return why and f"pushed {direction.lower()}, it would {why}"

    @staticmethod
    def _stay(people) -> bool:
        """Whether people were read and each one's movement type keeps them in place."""
        return bool(people) and all(p is not None and p.movement in rommaps.STANDING for p in people)

    @classmethod
    def _standing(cls, tile, who) -> str:
        """The line for a person in the way at tile, who as npcs.ahead read them (None: not read)."""
        return STANDING.format(tile=tile) + (STAYS if cls._stay([who]) else MAY_MOVE)

    def _expectedTile(self, tile, move):
        dc, dr = STEP_DELTA[move]
        return (tile[0] + dc, tile[1] + dr)

    def _markCollectedIfItem(self, plan):
        t = plan['target']
        if t.get('tile'):
            self.collectedItems.add((t['map'], t['tile'][0], t['tile'][1]))

    def _converse(self, budget=CONVERSE_PRESS_LIMIT):
        """Press A until the text box that just opened is gone.

        Returns (presses, ending), where ending is 'closed', 'battle' or
        'budget'.

        This is deliberately not what every interact target gets. Advancing text
        is safe; what follows the text is not always text. A Poke Mart clerk's
        first A opens a buy/sell menu, where more A presses start choosing items
        and paying for them, and a healer who asks "shall I heal them?" wants an
        answer, not a mash. So this belongs to the callers that know their NPC
        only talks - and it stops the moment a battle starts, because a gym
        leader's greeting ends in one.
        """
        presses = 0
        while presses < budget:
            state = self._positionState()
            if state and state.get('in_battle'):
                return presses, 'battle'
            if not self._boxUp():
                return presses, 'closed'
            self._tap('A')
            presses += 1
            gametime.sleep(self.client, CONVERSE_SETTLE)
        return presses, 'budget'

    def controlsLocked(self) -> bool:
        """The game holds the player: a step refused now is no wall. A menu the picture misses holds it too."""
        if self.client is None:
            return False
        try:
            return bool(self.client.peek(FIELD_LOCK, 1)[0])
        except (MGBAError, ValueError):
            return False

    def lockHolds(self) -> bool:
        """controlsLocked, unless it lets go within LOCK_SETTLE: the warp that ends a walk sets it for about 0.1 s,
        and a report built meanwhile told the model the game held it. A menu or scene keeps it set."""
        expired = gametime.deadline(self.client, LOCK_SETTLE)
        while self.controlsLocked():
            if expired():
                return True
            gametime.sleep(self.client, SETTLE_DELAY)
        return False

    def _boxNow(self) -> bool:
        """_boxUp in one look, for a press that must not wait a second when nothing is up."""
        return self.controlsLocked() or bool(dialog.boxState(self.client))

    def _boxUp(self):
        """Is there a text box on screen, or anything else holding the controls? Polled, because boxes take
        time to draw.

        Waiting costs a second only on the read that ends a conversation, since
        every other one finds its box on the first look.
        """
        expired = gametime.deadline(self.client, CONVERSE_OPEN)
        while True:
            if self._boxNow():
                return True
            if expired():
                return False
            time.sleep(CONVERSE_OPEN_DELAY)

    def _result(self, status, description, steps, reason):
        return {"status": status, "goal": description, "steps": steps,
                "reason": reason}


# ─────────────────────────────────────────────────────────────────────────
# Interactive test console
# ─────────────────────────────────────────────────────────────────────────

HELP = """Commands:
  <number>            walk to that numbered destination
  goto <name>         walk to a landmark / named object
  heal                walk to the nearest Pokemon Center
  catch <species>     walk to the nearest grass holding that species
  collect <item>      walk to the nearest uncollected item
  step <dir>          take one verified step (u/d/l/r) - exercises the
                      turn-then-move handling on its own
  face <dir>          turn in place without stepping
  tap <button> [n]    raw button tap, no verification
  where               re-observe and print the current fix
  state               pretty-print GAME_STATE
  species             list species tagged in grass patches
  refresh             re-observe and redraw the destination list
  help / quit
"""

DIR_ALIASES = {'u': 'Up', 'up': 'Up', 'd': 'Down', 'down': 'Down',
               'l': 'Left', 'left': 'Left', 'r': 'Right', 'right': 'Right'}


def _words(text: str) -> str:
    """The letters of a menu line or a map name, lowercase: "ONE ISLAND" and "OneIsland_Harbor" start alike."""
    return "".join(c for c in text.lower() if c.isalpha())


def _printFix(nav, fix, state, gameState=None):
    if fix is None:
        if state and state.get('in_battle'):
            print("Location: IN BATTLE (no overworld fix)")
        else:
            print("Location: unknown - dialog, cutscene, or unmatched screen")
    else:
        print(f"Location: {fix['mapName']} tile {tuple(fix['tile'])}  "
              f"via {fix.get('source', '?')}")
    if state:
        # POSITION is flat; GAME_STATE nests these under 'player'.
        p = state.get('player', state)
        extra = ""
        if gameState:
            gp = gameState.get('player', {})
            extra = (f"  badges={gp.get('badges')} "
                     f"party={gameState.get('party_count')}")
        print(f"RAM:      bank={p.get('map_bank')} num={p.get('map_number')} "
              f"pos=({p.get('x')}, {p.get('y')}){extra}")
    if fix is None and state:
        p = state.get('player', state)
        bank, num = p.get('map_bank'), p.get('map_number')
        if bank is not None and not state.get('in_battle'):
            print(f"Hint:     RAM knows the id ({bank},{num}) but the ROM's "
                  f"map list has no map for it.")
    print(f"Facing:   {nav.facing or 'unknown'}"
          + (f"   warp stack: {nav.warpStack}" if nav.warpStack else ""))


def _printDestinations(entries):
    if not entries:
        print("\nNo destinations known (no objects or items in tile data).")
        return
    print("\nNearby destinations:")
    for i, e in entries:
        tag = f"[{e['category']}]"
        dist = f"{e['steps']:>4} steps" if e['found'] else "  no route"
        print(f"  {i:>3}. {dist}  {tag:<16} {e['name']:<22} "
              f"{e['map']} {e['tile']}")


def interactive(nav):
    print("=== Navigator test console ===")
    print(HELP)

    entries = []

    def refresh():
        fix, state = nav.observe()
        gs = nav._gameState()   # interactive, so the richer display is worth it
        print()
        _printFix(nav, fix, state, gs)
        found = nav.nearby(fix=fix, gameState=gs) if fix else []
        listed = list(enumerate(found, 1))
        _printDestinations(listed)
        return listed

    entries = refresh()

    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        parts = line.split()
        cmd = parts[0].lower()
        arg = " ".join(parts[1:]) if len(parts) > 1 else None

        try:
            if cmd.isdigit():
                idx = int(cmd)
                match = dict(entries).get(idx)
                if match is None:
                    print(f"No destination {idx}. Try 'refresh'.")
                    continue
                if not match['found']:
                    print(f"{match['name']}: no route ({match['reason']})")
                    continue
                print(f"-> {match['name']} on {match['map']} {match['tile']}")
                print(nav.goToTile(match['map'], match['tile'],
                                   interact=match['interact'],
                                   label=f"go to {match['name']}"))
                entries = refresh()
            elif cmd == 'goto' and arg:
                print(nav.goTo(arg))
                entries = refresh()
            elif cmd == 'heal':
                print(nav.goHeal())
                entries = refresh()
            elif cmd == 'catch' and arg:
                print(nav.goCatch(arg))
                entries = refresh()
            elif cmd == 'collect' and arg:
                print(nav.collect(arg))
                entries = refresh()
            elif cmd == 'step' and arg:
                d = DIR_ALIASES.get(arg.lower())
                if d is None:
                    print("Usage: step <up|down|left|right>")
                    continue
                print(f"step {d}: {nav._step(d)}  (now facing {nav.facing})")
            elif cmd == 'face' and arg:
                d = DIR_ALIASES.get(arg.lower())
                if d is None:
                    print("Usage: face <up|down|left|right>")
                    continue
                print(f"face {d}: {'ok' if nav._face(d) else 'displaced'}")
            elif cmd == 'tap' and arg:
                tapParts = arg.split()
                frames = int(tapParts[1]) if len(tapParts) > 1 else 16
                nav._tap(tapParts[0].upper(), frames)
                nav.facing = DIR_ALIASES.get(tapParts[0].lower(), nav.facing)
                print(f"tapped {tapParts[0].upper()} for {frames} frames")
            elif cmd == 'where':
                fix, state = nav.observe()
                print()
                _printFix(nav, fix, state, nav._gameState())
            elif cmd == 'state':
                gs = nav._gameState()
                if gs is None:
                    print("GAME_STATE unavailable.")
                else:
                    print_game_state(gs)
            elif cmd == 'species':
                names = nav.species()
                print(", ".join(names) if names else "(none tagged)")
            elif cmd == 'refresh':
                entries = refresh()
            elif cmd in ('help', '?'):
                print(HELP)
            elif cmd in ('quit', 'exit', 'q'):
                break
            else:
                print(f"Unknown command: {cmd!r}. Type 'help'.")
        except (MGBAError, ValueError) as e:
            print(f"Error: {e}")
        except ConnectionError as e:
            print(f"Connection lost: {e}")
            break

    print("Disconnected.")


def main():
    argv = sys.argv[1:]
    with Navigator() as nav:
        if not argv:
            interactive(nav)
            return
        cmd = argv[0].lower()
        arg = argv[1] if len(argv) > 1 else None
        if cmd == 'heal':
            print(nav.goHeal())
        elif cmd == 'catch' and arg:
            print(nav.goCatch(arg))
        elif cmd == 'goto' and arg:
            print(nav.goTo(arg))
        elif cmd == 'collect' and arg:
            print(nav.collect(arg))
        elif cmd == 'where':
            print(nav.locate())
        elif cmd == 'nearby':
            _printDestinations(list(enumerate(nav.nearby(), 1)))
        else:
            print("Usage: python navigator.py [heal | catch <species> | "
                  "goto <landmark> | collect <item> | where | nearby]")
            print("       (no arguments starts the interactive console)")


if __name__ == '__main__':
    main()
