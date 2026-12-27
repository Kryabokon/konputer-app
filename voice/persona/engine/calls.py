"""The two calls a host makes. Both take a dict, return a dict, and never raise."""
import math
from datetime import datetime

from . import director, meter, moments, reactions, situation, traits
from .config import DIALS, Config


def _dials(raw, problems):
    if not isinstance(raw, dict):
        raise ValueError("'dials' must be an object")
    good = {}
    for name in DIALS:
        if name not in raw:
            continue
        value = raw[name]
        if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100:
            good[name] = value
        else:
            problems.append(f"dial {name!r} is not a number from 0 to 100, ignored")
    return good


def _text(data, key):
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{key!r} must be text")
    return value


def _list_of_text(data, key):
    value = data.get(key) or []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{key!r} must be a list of text")
    return value


def _nothing(problems):
    return {"directions": [], "offered": [], "situation": [], "shift": {}, "problems": problems}


def direct(data, config=Config()):
    """Before a reply. Any trouble means no directions, with the reason under "problems"."""
    problems = []
    try:
        if not config.enabled:
            return _nothing(problems)
        dials = _dials(data.get("dials", {}), problems)
        if config.traits_dir is not None:
            for name in dials:
                traits.load(config.traits_dir, name)
        if "readings" in data:
            readings = meter.check(data["readings"])
        elif config.readings_file is not None:
            readings = meter.recent(config.readings_file, _text(data, "project"))
        else:
            readings = []
        now = datetime.fromisoformat(data["now"]) if data.get("now") else None
        moment = situation.detect(
            _text(data, "text"), failed=data.get("failed") is True, costly=data.get("costly") is True,
            earlier=_list_of_text(data, "earlier"), now=now, late_from=config.late_from, late_to=config.late_to)
        rounds = data.get("rounds", 0)
        if type(rounds) is not int:
            raise ValueError("'rounds' must be a whole number")
        # Anything but a clear no keeps swearing off.
        no_swearing = data.get("no_swearing") not in (None, False)
        lean = reactions.lean(config.reactions_file) if config.reactions_file is not None else {}
        callback = None
        if config.moments_file is not None:
            moments.load(config.moments_file)   # a broken file is reported even when nothing would be picked
            if now is not None and "humor" not in moment.shift():
                callback = moments.pick(_text(data, "project"), _text(data, "text"), now, config.moments_file)
        chosen = director.choose(dials, moment, readings, no_swearing, rounds, lean, callback)
        out = {"directions": list(chosen.lines), "offered": list(chosen.offered),
               "situation": moment.names(), "shift": moment.shift(), "problems": problems}
        if chosen.moment is not None:
            out["moment"] = chosen.moment
        return out
    except Exception as err:  # the promise to the host: a reply is never blocked
        return _nothing(problems + [f"{type(err).__name__}: {err}"])


def measure(data, config=Config()):
    """After a reply. The reading is returned even when it could not be saved."""
    reading, kept, problems = None, 0, []
    try:
        if not config.enabled:
            return {"reading": None, "kept": 0, "problems": problems}
        if "reply" not in data:
            raise ValueError("'reply' is missing")
        offered = None if data.get("offered") is None else _list_of_text(data, "offered")
        judges = {"dry_remark": config.dry_remark, "unasked_idea": config.unasked_idea}
        reading, problems = meter.measure(_text(data, "reply"), offered, judges)
        if config.readings_file is not None:
            kept, more = meter.keep(config.readings_file, _text(data, "project"), reading)
            problems += more
        if data.get("moment") and config.moments_file is not None:
            # Whether it was really used cannot be seen, so an offer counts. Better one joke too few than the same one again.
            now = datetime.fromisoformat(data["now"]) if data.get("now") else datetime.now()
            moments.used(_text(data, "project"), _text(data, "moment"), now, config.moments_file)
    except Exception as err:  # same promise
        problems = problems + [f"{type(err).__name__}: {err}"]
    return {"reading": reading, "kept": kept, "problems": problems}
