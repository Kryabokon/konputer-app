"""What the human said about the jokes, and which kinds it leans towards.

Only a spoken or tapped reaction is recorded. Silence says nothing and is never counted.
"""
import json
import os
import re
from pathlib import Path

from .files import locked, write
from .situation import plain

KINDS = ("callback", "understatement", "sarcasm", "silly")
KEEP = 50
ENOUGH = 5        # reactions to one kind before it means anything
MAX_JOKE = 200    # characters, enough to recognise it


class ReactionsError(ValueError):
    """The reactions file exists and is not in the expected shape."""


def _load(path):
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError as err:
        raise ReactionsError(f"reactions file is not JSON: {err}") from err
    if not isinstance(rows, list):
        raise ReactionsError("reactions file must be a JSON list")
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") not in KINDS or not isinstance(row.get("liked"), bool):
            raise ReactionsError("a reaction needs a known 'kind' and a true or false 'liked'")
    return rows[-KEEP:]


def record(kind, joke, liked, now, file):
    """Keep one reaction, with the joke it answers. now: a datetime. Returns how many are kept, and any problems.

    A broken file is set aside as <name>.broken and a new one started, as the meter does with its readings.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}, known: {', '.join(KINDS)}")
    if not isinstance(liked, bool):
        raise ValueError("'liked' must be true or false: no reaction is not recorded")
    problems = []
    with locked(file):
        try:
            rows = _load(file)
        except ReactionsError as err:
            os.replace(file, f"{file}.broken")
            problems.append(f"{err}; set aside as {Path(file).name}.broken")
            rows = []
        rows.append({"at": now.isoformat(timespec="seconds"), "kind": kind, "liked": liked,
                     "joke": " ".join(joke.split())[:MAX_JOKE]})
        rows = rows[-KEEP:]
        write(file, json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    return len(rows), problems


def lean(file):
    """{kind: "towards" or "away"}, the clearest first. A kind with under five reactions, or a tie, is left out.

    No file yet means no lean. Raises ReactionsError for a broken one.
    """
    rows = _load(file)
    scores = {}
    for kind in KINDS:
        votes = [row["liked"] for row in rows if row["kind"] == kind]
        score = 2 * sum(votes) - len(votes)   # liked minus not liked
        if len(votes) >= ENOUGH and score:
            scores[kind] = score
    clearest = sorted(scores, key=lambda kind: -abs(scores[kind]))
    return {kind: "towards" if scores[kind] > 0 else "away" for kind in clearest}


_LAUGH = r"(?:(?:ha){1,6}h?|(?:he){2,6}|lol|lmao)"
_AROUND = rf"(?:{_LAUGH}|ok|okay|oh|well|yeah|yes|no|hey|man|wow|sorry|nah)"
_THAT = r"(?:(?:that|this|it)(?: one| joke)?(?:'s| is| was)|(?:the|your|that|this) (?:last )?(?:joke|one) (?:is|was)|you're|you are|was)"
_VERY = r"(?: (?:so|really|pretty|quite|actually|genuinely|very|just))?"
_FUNNY = r"(?:funny|hilarious)"
_NO_HIT = re.compile(
    rf"(?:{_THAT} )?(?:not|never) (?:even |very |really |that |so |at all )?funny(?: at all)?"
    rf"|(?:that|this|it|the joke|that joke) ?(?:wasn'?t|isn'?t|was not|is not) (?:even |very |really |that |so )?funny(?: at all)?"
    rf"|(?:{_THAT} )?(?:unfunny|(?:a )?(?:bad|lame) (?:joke|one))")
# "very funny" on its own is as often sarcasm, so it says nothing.
_HIT = re.compile(
    rf"{_THAT}{_VERY} {_FUNNY}|(?:so |really |pretty )?funny|hilarious"
    rf"|(?:{_THAT} )?(?:a )?(?:really )?good (?:one|joke)|(?:that|this|you) made me laugh")
_TRIM = re.compile(rf"^(?:{_AROUND} )+|(?: {_AROUND})+$")


def heard(text):
    """True for "that was funny", False for "not funny", None when the message is anything more or a question."""
    text = plain(text).lower()
    if "?" in text:
        return None
    words = _TRIM.sub("", " ".join(re.sub(r"[^\w']+", " ", text).split()))
    if _NO_HIT.fullmatch(words):
        return False
    return True if _HIT.fullmatch(words) else None
