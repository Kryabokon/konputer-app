"""Turn dials, situation and recent readings into at most two short directions, or none.

A dial is a ceiling. The director may offer room under it and may point out that it was passed. It never asks for
more of something to reach a number. It keeps no state, so a situation shift ends with the reply it was made for.
"""
from dataclasses import dataclass
from typing import Optional, Tuple

from .situation import Situation
from .traits import band

MAX_DIRECTIONS = 2
MAX_WORDS = 19      # under 20, all directions together
LOOK_BACK = 3       # replies a correction is judged on

# Most replies in the last ten that may carry one.
REMARKS = {"Low": 0, "Middle": 2, "High": 4}
IDEAS = {"Low": 0, "Middle": 1, "High": 3}
# Rounds of argument before it is done the human's way.
ROUNDS = {"Low": 1, "Middle": 2, "High": 3}
# Average words per reply, over the look back. High has no limit.
WORDS = {"Low": 60, "Middle": 150}
# Softeners allowed across the look back. Low has no limit.
SOFTENERS = {"Middle": 4, "High": 1}

_TOWARDS = {"understatement": "A dry understatement", "sarcasm": "A touch of sarcasm", "silly": "A silly turn of phrase"}
_AWAY = {"understatement": "no understatement", "sarcasm": "no sarcasm", "silly": "nothing silly"}


@dataclass(frozen=True)
class Directions:
    lines: Tuple[str, ...] = ()
    offered: Tuple[str, ...] = ()   # dials whose ceiling this reply may use: hand back to the meter
    moment: Optional[str] = None    # the callback offered, if any


def _for_situation(now: Situation):
    parts = []
    if "humor" in now.shift():
        parts.append("No jokes.")
    if now.failed and now.costly:
        parts.append("Say what failed, then the risk, plainly.")
    elif now.failed:
        parts.append("Say what went wrong first, plainly.")
    elif now.costly:
        parts.append("Name the risk first, plainly.")
    if "detail" in now.shift():
        parts.append("Keep it short.")
    return " ".join(parts)


def _used(reading, dial, measure):
    """Whether a reply used up one place under the ceiling. Unmeasured counts as used unless nothing was offered."""
    seen = reading.get(measure)
    if seen is not None:
        return bool(seen)
    offered = reading.get("offered")
    return offered is None or dial in offered


def _room(readings, dial, measure, ceiling):
    """Room under a ceiling. Without readings the ceiling cannot be kept, so there is none."""
    if not readings or _used(readings[-1], dial, measure):
        return False
    return sum(_used(r, dial, measure) for r in readings) < ceiling


def _remark(lean):
    """Room for wit, always inside the answer. The kinds the human liked or did not shape the wording, never how often."""
    # A callback needs a moment, so liking them changes nothing here.
    for kind, way in lean.items():
        if way == "towards" and kind in _TOWARDS:
            return f"{_TOWARDS[kind]} may sit inside the answer."
    for kind, way in lean.items():
        if way == "away" and kind in _AWAY:
            return f"A dry turn of phrase may sit inside the answer, {_AWAY[kind]}."
    return "A dry turn of phrase may sit inside the answer."


def _corrections(levels, recent):
    """Ceilings the last replies went over."""
    if not recent:
        return
    softeners = sum(r["softeners"] for r in recent)
    if softeners > SOFTENERS.get(levels.get("directness"), float("inf")):
        yield "Verdict first, no hedging."
    words = sum(r["words"] for r in recent) / len(recent)
    if words > WORDS.get(levels.get("detail"), float("inf")):
        yield "Shorter than your last replies."
    casual = levels.get("casual")
    if casual in ("Low", "Middle") and any(r["swears"] for r in recent):
        yield "No swear words."
    if casual == "Low" and any(r["slang"] for r in recent):
        yield "Full sentences, no slang."


def choose(dials, situation=Situation(), readings=(), no_swearing=False, rounds=0, lean=None, moment=None) -> Directions:
    """dials: name to 0-100. readings: oldest first. rounds: times it has already argued this point.

    lean: from reactions.lean. moment: a callback that fits this message, from moments.pick.
    """
    lean = lean or {}
    levels = {name: band(value) for name, value in dials.items()}
    readings = list(readings)[-10:]
    shift = situation.shift()

    wanted = []   # (line, dial offered or None), most important first
    if situation.names():
        wanted.append((_for_situation(situation), None))
    if "persistence" in levels and rounds >= ROUNDS[levels["persistence"]]:
        wanted.append(("Case made. Do it their way.", None))
    if not shift:
        wanted += [(line, None) for line in _corrections(levels, readings[-LOOK_BACK:])]
        if _room(readings, "humor", "dry_remark", REMARKS.get(levels.get("humor"), 0)):
            if moment and lean.get("callback") != "away":
                wanted.append((f"You may recall this inside the answer: {moment}.", "humor"))
            wanted.append((_remark(lean), "humor"))   # skipped when the callback above got in
        if _room(readings, "initiative", "unasked_idea", IDEAS.get(levels.get("initiative"), 0)):
            wanted.append(("One unasked idea is fine if useful.", "initiative"))
    # The host's standing prompt already says no swearing. A reminder is for when it slipped, and it never takes a place
    # from anything else.
    if no_swearing and any(r["swears"] for r in readings[-LOOK_BACK:]):
        wanted.append(("No swear words.", None))

    lines, offered, words, recalled = [], [], 0, None
    for line, dial in wanted:
        if line in lines or (dial and dial in offered):
            continue
        size = len(line.split())
        if len(lines) < MAX_DIRECTIONS and words + size <= MAX_WORDS:
            lines.append(line)
            words += size
            if dial:
                offered.append(dial)
            if moment and line.endswith(f": {moment}."):
                recalled = moment
    return Directions(tuple(lines), tuple(offered), recalled)
