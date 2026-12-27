"""Measure a reply with code, and keep the last ten readings per project in one JSON file.

What needs a model is a function the host may supply. Without one the value is None and listed under "unmeasured".
"""
import json
import os
import re
from pathlib import Path

from .files import locked, write
from .situation import plain

KEEP = 10

_WORD = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
_FENCE = re.compile(r"^[ \t]*(```|~~~).*?(?:^[ \t]*\1[ \t]*$|\Z)", re.M | re.S)
_LIST_MARK = re.compile(r"^[ \t]*(?:[-*+>]|#+|\d+[.)])[ \t]+", re.M)
_ABBREVIATION = re.compile(r"\b(e\.g|i\.e|vs|Mr|Mrs|Ms|Dr)\.")
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"')*_]*\s+|\n+")

_VERDICT = re.compile(
    r"\b(?:yes|yep|yeah|nope|nah)\b"
    r"|(?:^|[,:] )no(?=[,.:!]|$)"
    r"|^(?:do it|don't|do not|go ahead|skip it|leave it)\b"
    r"|\bi(?: would|'d)(?:n't| not)?\b(?! (?:like|love) to\b)"
    r"|\bi (?:still |also |fully )?(?:agree|disagree)\b"
    r"|\b(?:good|bad|better|worse|wrong|right) (?:idea|call|plan|move)\b"
    r"|\b(?:not )?worth (?:it|doing|the)\b", re.I)
_SOFTENER = re.compile(
    r"\b(?:maybe|perhaps|possibly|arguably|somewhat|might|could be"
    r"|i (?:think|feel|guess|suppose)|it seems|seems like|to be fair"
    r"|(?<!what )(?<!which )(?<!this )(?<!that )(?<!the )(?<!any )(?<!some )(?<!a )(?:kind|sort) of)\b", re.I)
_CONTRACTION = re.compile(
    r"\b[^\W_]+(?:n't|'(?:re|ve|ll|d|m))\b|\b(?:it|that|there|here|what|who|where|when|how|let|he|she)'s\b", re.I)
_SLANG = re.compile(
    r"\b(?:gonna|wanna|gotta|kinda|sorta|dunno|lemme|gimme|yeah|yep|nope|nah|ain't|y'all|dude|lol)\b", re.I)
_SWEAR = re.compile(
    r"\b(?:damn(?:ed|it)?|dammit|(?:what|who|where|how|why) the hell|hell (?:yes|yeah|no)|(?:as|bloody) hell"
    r"|(?:bull)?shit\w*|crap(?:py)?|\w*fuck\w*|(?:ass|arse)holes?|(?:dumb|bad)ass|half-assed|bastards?|bitch\w*"
    r"|piss(?:ed)?)\b", re.I)


class ReadingsError(ValueError):
    """The readings file exists and is not in the expected shape."""


def sentences(text):
    text = _ABBREVIATION.sub(lambda m: m.group(1).replace(".", ""), text)
    return [s.strip() for s in _SENTENCE_END.split(text) if _WORD.search(s)]


def _verdict(parts):
    """first, later or none. None found is not a fault: most replies have no idea to judge."""
    for place, sentence in enumerate(parts):
        if _VERDICT.search(sentence.lstrip("*_\"'")):
            return "later" if place else "first"
    return "none"


def _count(pattern, text):
    return sum(1 for _ in pattern.finditer(text))


def measure(reply, offered=None, judges=None):
    """One reading, and the problems met. Code blocks are left out. offered: what the director offered, if known."""
    text = _LIST_MARK.sub("", _FENCE.sub("\n", plain(reply)))
    parts = sentences(text)
    reading = {
        "words": len(_WORD.findall(text)),
        "sentences": len(parts),
        "verdict": _verdict(parts),
        "softeners": _count(_SOFTENER, text),
        "contractions": _count(_CONTRACTION, text),
        "slang": _count(_SLANG, text),
        "swears": _count(_SWEAR, text),
        "offered": None if offered is None else list(offered),
    }
    problems, unmeasured = [], []
    for name in ("dry_remark", "unasked_idea"):
        judge, value = (judges or {}).get(name), None
        if judge is not None:
            try:
                value = judge(reply)
                if not isinstance(value, bool):
                    problems.append(f"{name}: judge returned {type(value).__name__}, not true or false")
                    value = None
            except Exception as err:  # a host's function: whatever it does, the reading stands
                problems.append(f"{name}: judge failed: {err}")
        reading[name] = value
        if value is None:
            unmeasured.append(name)
    reading["unmeasured"] = unmeasured
    return reading, problems


_COUNTS = ("words", "sentences", "softeners", "contractions", "slang", "swears")


def check(rows):
    """Refuse readings the director could not use."""
    if not isinstance(rows, list):
        raise ReadingsError("readings must be a list")
    for row in rows:
        if not isinstance(row, dict) or any(type(row.get(k)) is not int for k in _COUNTS):
            raise ReadingsError("a reading is missing a count")
        if not isinstance(row.get("offered"), (list, type(None))):
            raise ReadingsError("a reading's 'offered' must be a list")
    return rows


def _load_all(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as err:
        raise ReadingsError(f"readings file is not JSON: {err}") from err
    if not isinstance(data, dict):
        raise ReadingsError("readings file must be a JSON object")
    for rows in data.values():
        check(rows)
    return data


def recent(path, project):
    """The project's readings, oldest first. No file yet means none. Raises ReadingsError for a broken one."""
    return _load_all(path).get(project, [])[-KEEP:]


def keep(path, project, reading):
    """Add a reading, drop all but the last ten, write atomically. Returns how many are kept and any problems.

    A broken file is set aside as <name>.broken and a new one started, or the engine would stay silent for good.
    """
    path = Path(path)
    problems = []
    with locked(path):
        try:
            data = _load_all(path)
        except ReadingsError as err:
            os.replace(path, f"{path}.broken")
            problems.append(f"{err}; set aside as {path.name}.broken")
            data = {}
        data[project] = (data.get(project, []) + [reading])[-KEEP:]
        write(path, json.dumps(data, indent=1))
    return len(data[project]), problems
