"""Builds flag_ids.json: every flag and var name in pokefirered's constants with its id, for objectives.py.

`flags` is the decomp name -> id, FLAG_* from flags.h with its START and SYS_FLAGS offsets resolved, and TRAINER_*
from opponents.h at TRAINER_FLAGS_START + the trainer's id (beating a trainer sets that bit, and flags.h names none).
Unnamed ids (FLAG_0x...) and the special flags at 0x4000 are left out: FLAGS in mgba_server.lua reads 0x000-0x8FF.
`vars` is the decomp name -> id of every saved VAR_* in vars.h, 0x4000-0x40FF (the save's vars[]), unnamed VAR_0x... left out.
`short` is NAMED_FLAGS from mgba_server.lua, the names the objectives already use, name -> ids (any one set counts).
Run from the repo root, with pokefirered cloned in .research/repos: python3 harness/flag_ids.py
"""

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONSTANTS = REPO / ".research/repos/pokefirered/include/constants"
LUA = Path(__file__).with_name("mGBA") / "mgba_server.lua"
OUT = Path(__file__).with_name("flag_ids.json")
FLAGS_COUNT = 0x900
VARS_START, VARS_END = 0x4000, 0x40FF


def defines(path: Path) -> dict:
    """name -> right-hand side of every plain #define, comments dropped."""
    out = {}
    for line in path.read_text().splitlines():
        m = re.match(r"#define\s+(\w+)\s+(.+?)\s*$", re.sub(r"//.*|/\*.*?\*/", "", line))
        if m:
            out[m.group(1)] = m.group(2)
    return out


def resolve(table: dict) -> dict:
    """name -> int. A right-hand side is a sum or difference of numbers and other names."""
    done = {}

    def value(name: str, trail=()) -> int:
        if name not in done:
            if name in trail:
                raise SystemExit(f"{name} is defined by itself")
            expr = re.sub(r"[A-Za-z_]\w*", lambda m: str(value(m.group(0), (*trail, name))) if m.group(0) in table
                          else m.group(0), table[name])
            if not re.fullmatch(r"[\d\sxXa-fA-F+\-()]+", expr):
                raise SystemExit(f"cannot read {name} = {table[name]!r}")
            done[name] = eval(expr)  # only digits and + - ( ), checked above
        return done[name]

    for name in table:
        try:
            value(name)
        except (SyntaxError, NameError, TypeError):
            pass  # a macro with arguments or a string: not a flag number
    return done


def luaShortNames() -> dict:
    table = re.search(r"local NAMED_FLAGS = \{(.*?)\n\}", LUA.read_text(), re.DOTALL)
    if not table:
        raise SystemExit("NAMED_FLAGS not found in mgba_server.lua")
    return {name: [int(i, 16) for i in re.findall(r"0x[0-9A-Fa-f]+", ids)]
            for name, ids in re.findall(r"^\s*(\w+) = \{([^}]*)\}", table.group(1), re.MULTILINE)}


def build() -> dict:
    flagsH = resolve(defines(CONSTANTS / "flags.h") | defines(CONSTANTS / "opponents.h"))
    flags = {n: v for n, v in flagsH.items() if n.startswith("FLAG_") and not n.startswith("FLAG_0x")
             and v < FLAGS_COUNT}
    trainerStart = flagsH["TRAINER_FLAGS_START"]
    opponents = resolve(defines(CONSTANTS / "opponents.h"))
    for name, trainer in opponents.items():
        if name.startswith("TRAINER_") and name != "TRAINER_NONE":
            flags[name] = trainerStart + trainer
    varsH = resolve(defines(CONSTANTS / "vars.h"))
    saved = {n: v for n, v in varsH.items() if n.startswith("VAR_") and not n.startswith("VAR_0x")
             and VARS_START <= v <= VARS_END}
    return {"flags": dict(sorted(flags.items(), key=lambda kv: (kv[1], kv[0]))),
            "vars": dict(sorted(saved.items(), key=lambda kv: (kv[1], kv[0]))), "short": luaShortNames()}


def render(data: dict) -> str:
    rows = ",\n".join(f"    {json.dumps(n)}: {v}" for n, v in data["flags"].items())
    varRows = ",\n".join(f"    {json.dumps(n)}: {v}" for n, v in data["vars"].items())
    short = ",\n".join(f"    {json.dumps(n)}: {json.dumps(ids)}" for n, ids in data["short"].items())
    return f'{{\n  "flags": {{\n{rows}\n  }},\n  "vars": {{\n{varRows}\n  }},\n  "short": {{\n{short}\n  }}\n}}\n'


if __name__ == "__main__":
    data = build()
    OUT.write_text(render(data))
    print(f"{OUT.name}: {len(data['flags'])} flags, {len(data['vars'])} vars, {len(data['short'])} short names")
