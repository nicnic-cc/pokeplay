"""Every RAM address pokeplay reads, and the ranges one GameSnapshot reads in one frame.

A spec is `<addr>:<len>` or `@<ptr>:<off>:<len>`, all hex. Lua only moves bytes; this table says which.
The decoders need each range named in SNAPSHOT_SPECS below.
"""

# Save blocks sit behind DMA pointers, so every read of them goes through the pointer.
SAVEBLOCK1_PTR = 0x03005008
SAVEBLOCK2_PTR = 0x0300500C

# Offsets within SaveBlock1 (pokefirered include/global.h).
SB1_X, SB1_Y = 0x0000, 0x0002
SB1_MAP_BANK, SB1_MAP_NUMBER = 0x0004, 0x0005
SB1_MONEY = 0x0290
SB1_BAG = 0x0310
SB1_FLAGS = 0x0EE0
SB1_VARS = 0x1000

# Bag pockets: (game name, offset within SaveBlock1, slots). Quantities XOR the security key's low 16 bits.
BAG_POCKETS = (
    ("items", SB1_BAG, 42),
    ("key_items", 0x03B8, 30),
    ("poke_balls", 0x0430, 13),
    ("tms_hms", 0x0464, 58),
    ("berries", 0x054C, 43),
)

# Offsets within SaveBlock2.
SB2_PLAYER_NAME, SB2_TRAINER_ID = 0x0000, 0x000A
SB2_SECURITY_KEY = 0x0F20

# Fixed addresses.
PARTY_COUNT = 0x02024029      # gPlayerPartyCount, live: a mon caught since the last save is missing from SB1's copy
PARTY = 0x02024284            # six 100-byte party structs
ENEMY_PARTY = 0x0202402C
BATTLE_MONS = 0x02023BE4      # four 0x58-byte battle structs
OBJECT_EVENTS = 0x02036E38    # sixteen 0x24-byte object structs
OBJECT_SLOT = 0x24
GMAIN = 0x030030F0

# gMain (IWRAM): the screen's callbacks, the keys held, and the inBattle bit.
GMAIN_CALLBACK1, GMAIN_CALLBACK2, GMAIN_SAVED_CALLBACK = 0x000, 0x004, 0x008
GMAIN_HELD_KEYS = 0x02C
GMAIN_STATE = 0x438
GMAIN_BATTLE_BYTE = 0x439
GMAIN_IN_BATTLE_BIT = 1
# gMain.heldKeys bits, in the order the legacy SCREEN lists them.
KEY_BITS = ((0x0001, "A"), (0x0002, "B"), (0x0004, "SELECT"), (0x0008, "START"),
            (0x0010, "RIGHT"), (0x0020, "LEFT"), (0x0040, "UP"), (0x0080, "DOWN"),
            (0x0100, "R"), (0x0200, "L"))

# gTasks (IWRAM): sixteen Task structs. The active func pointers name the UI overlays running.
GTASKS = 0x03005090
TASK_COUNT, TASK_SIZE = 16, 0x28
TASK_FUNC, TASK_ACTIVE = 0x00, 0x04

# gStringVar4 (EWRAM): the current message-box text, every page expanded.
GSTRINGVAR4 = 0x02021D18

# gObjectEvents fields (pokefirered struct ObjectEvent). Coords are stored +7.
OBJECT_COUNT = 16
OBJECT_FLAGS, OBJECT_SPRITE, OBJECT_LOCAL_ID = 0x00, 0x05, 0x08
OBJECT_MAP_NUMBER, OBJECT_MAP_BANK = 0x09, 0x0A
OBJECT_COORDS, OBJECT_FACING = 0x0C, 0x18
OBJECT_COORD_BIAS = 7
OBJECT_IS_PLAYER = 0x10000
PLAYER_LOCAL_ID = 255

# Battle RAM: gBattleTypeFlags, each battler's party slot and input state, and the turn's picks.
BATTLE_TYPE_FLAGS = 0x02022B4C
BATTLER_PARTY_INDEXES = 0x02023BCE   # u16 per battler
ABSENT_BATTLERS = 0x02023D70         # bit n: battler n is gone with nobody to replace it
BATTLE_INPUT = 0x02023E82            # one byte per battler: 3 and up once its choice is taken
CHOSEN_MOVES = 0x02023DC4            # gChosenMoveByBattler, u16 per battler
BATTLE_STRUCT_PTR = 0x02023FE8       # gBattleStruct; its moveTarget[4] sits at +0x0C
BATTLE_STRUCT_MOVE_TARGET = 0x0C

# Sizes: enough for every section a snapshot carries.
PARTY_BYTES, ENEMY_PARTY_BYTES = 0x258, 0x258
BATTLE_BYTES, OBJECT_BYTES, GMAIN_BYTES = 0x160, 0x240, 0x440
BAG_BYTES, FLAGS_BYTES, VARS_BYTES = 0x400, 0x120, 0x200
GTASKS_BYTES, DIALOG_BYTES = TASK_COUNT * TASK_SIZE, 0x200
BATTLER_COUNT = 4

# gMain's inBattle bit: byte 0x439, bit 1.
GMAIN_IN_BATTLE, GMAIN_IN_BATTLE_BIT = 0x439, 1

# Badge flags are 0x820-0x827, in the flag bitfield that starts SB1_FLAGS bytes into SaveBlock1.
BADGE_FLAG_START = 0x0820
FLAG_COUNT = 0x900   # flag ids 0x000-0x8FF, the range the legacy FLAGS command reads
VAR_START = 0x4000   # the first saved var's id; VARS_BYTES holds 0x100 of them


def _absolute(addr: int, length: int) -> str:
    return f"0x{addr:08X}:0x{length:X}"


def _indirect(ptr: int, offset: int, length: int) -> str:
    return f"@{ptr:08X}:0x{offset:X}:0x{length:X}"


# The one list of ranges. game.read sends them in this order, and decode splits the blob by it.
SNAPSHOT_SPECS = {
    "party_count": _absolute(PARTY_COUNT, 1),
    "party": _absolute(PARTY, PARTY_BYTES),
    "enemy_party": _absolute(ENEMY_PARTY, ENEMY_PARTY_BYTES),
    "battle_mons": _absolute(BATTLE_MONS, BATTLE_BYTES),
    "battle_type_flags": _absolute(BATTLE_TYPE_FLAGS, 4),
    "battler_party_indexes": _absolute(BATTLER_PARTY_INDEXES, 2 * BATTLER_COUNT),
    "absent_battlers": _absolute(ABSENT_BATTLERS, 1),
    "battle_input": _absolute(BATTLE_INPUT, BATTLER_COUNT),
    "chosen_moves": _absolute(CHOSEN_MOVES, 2 * BATTLER_COUNT),
    "battle_struct": _indirect(BATTLE_STRUCT_PTR, BATTLE_STRUCT_MOVE_TARGET, BATTLER_COUNT),
    "objects": _absolute(OBJECT_EVENTS, OBJECT_BYTES),
    "gmain": _absolute(GMAIN, GMAIN_BYTES),
    "gtasks": _absolute(GTASKS, GTASKS_BYTES),
    "dialog_text": _absolute(GSTRINGVAR4, DIALOG_BYTES),
    "player": _indirect(SAVEBLOCK1_PTR, SB1_X, SB1_MAP_NUMBER + 1),
    "money": _indirect(SAVEBLOCK1_PTR, SB1_MONEY, 4),
    "bag": _indirect(SAVEBLOCK1_PTR, SB1_BAG, BAG_BYTES),
    "flags": _indirect(SAVEBLOCK1_PTR, SB1_FLAGS, FLAGS_BYTES),
    "vars": _indirect(SAVEBLOCK1_PTR, SB1_VARS, VARS_BYTES),
    "trainer": _indirect(SAVEBLOCK2_PTR, SB2_PLAYER_NAME, SB2_TRAINER_ID + 2),
    "security_key": _indirect(SAVEBLOCK2_PTR, SB2_SECURITY_KEY, 4),
}


def specs() -> tuple[str, ...]:
    """The spec line one snapshot asks for, in the order decode reads it."""
    return tuple(SNAPSHOT_SPECS.values())
