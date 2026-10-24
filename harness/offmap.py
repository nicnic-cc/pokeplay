"""Before the game reaches the map (title, menus, Oak's speech) RAM reads map 0,0 at tile 0,0.

Upstream takes that for a real map and offers walking; these hooks tell the model it is not on the map yet.
Map 0,0 is a link-battle room no single-player game can be in, so the test needs no per-ROM screen ids.
"""

import naming_screen

INTRO_RAM = (0, 0, 0, 0)

NOT_ON_MAP = ("The game has not reached the map yet: this is the title screen, a menu or the opening "
              "speech. There is nowhere to walk. Look at the screenshot and press A to move it on. "
              "Your objective starts once you are on the map.")


def ramOf(state: dict) -> tuple:
    p = state.get("player") or {}
    return (p.get("map_bank"), p.get("map_number"), p.get("x"), p.get("y"))


def markOffMap(obs, state: dict):
    """Turn an off-map observation into a text-box turn: press and note only, no map, places or objective.

    Same move upstream makes for a wiped party (see _partyWiped). The naming keyboard keeps its own context.
    """
    if state.get("in_battle") or ramOf(state) != INTRO_RAM:
        return
    obs.dialogOpen, obs.dialogDoubted, obs.choiceOpen = True, False, False
    obs.dialogText, obs.dialogTextLive = "", False  # NOTE carries the harness's words; "It says:" quotes only the game
    obs.note = " ".join(n for n in (NOT_ON_MAP, obs.note) if n)
    obs.noDialogNotice, obs.lostOnMap = False, False
    obs.fix, obs.destinations, obs.hidden = None, [], 0
    obs.objectiveText = ""


def pressEffect(before: tuple, after: tuple) -> str:
    """What a button press did while off the map; "" when neither side was, so upstream's own answer stands.

    Upstream judges a press by a text box or a moved tile; in the intro neither shows, and it says "walk instead".
    """
    if after == INTRO_RAM:
        return " - the game is still before the map; look at the screenshot to see what changed"
    if before == INTRO_RAM:
        return " - the game has reached the map; you can walk now"
    return ""


def namingBlock(state: dict, soFar: str) -> str:
    """The report's naming block for the intro keyboards; "" leaves upstream's Pokemon-nickname block in place.

    Upstream's text is written for a nickname, and the model named itself SPARKY. Which person: the screen says.
    """
    if ramOf(state) != INTRO_RAM:
        return ""
    lines = [("THE GAME IS ASKING FOR A PERSON'S NAME, NOT A POKEMON'S: first your own (the player), "
              "then your rival's. The top of the screenshot says which: \"YOUR NAME?\" or \"RIVAL's NAME?\"."),
             "  An on-screen keyboard is up. Do not press letters one at a time."]
    if soFar:
        lines.append(f'  Typed so far (it will be cleared first): "{soFar}"')
    lines.append("  Make one up with some wit: a pun, a food, a tiny joke. Not the word PLAYER or RIVAL, "
                 "not your role, not a name from the Pokemon games, and not the name you gave the other person.")
    lines.append("  Answer with `name <name>`, 1-7 letters, and the keyboard will be typed and confirmed for you.")
    return "\n".join(lines)


class IntroNames:
    """Names confirmed on the intro keyboards since the last load: the rival's may not repeat the player's.

    The model once named both TOAST; the prompt asked for a different name and it did not listen.
    """

    def __init__(self):
        self.given = []

    @staticmethod
    def norm(name: str) -> str:
        return naming_screen.sanitize(name)[0]  # compared as the keyboard will type it, not as asked

    def clash(self, state: dict, wanted: str) -> str:
        """Why `wanted` is refused on this keyboard, or "" to type it."""
        if ramOf(state) != INTRO_RAM or self.norm(wanted) not in self.given:
            return ""
        return (f"{self.norm(wanted)} is taken: you gave that name on the other keyboard. This one wants a "
                "different person's name (the top of the screen says whose), so make up another")

    def add(self, state: dict, name: str):
        if ramOf(state) == INTRO_RAM:
            self.given.append(self.norm(name))
