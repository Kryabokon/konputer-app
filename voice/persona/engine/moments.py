"""Callbacks: a short list of things both would remember, in a markdown file the human can read and edit.

One moment a line: date | project | the moment | times used | last used. "demo, shared" as project lets every project use it.
What belongs here is the human's choice. Bad news, health, money and other people do not.
"""
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Optional

from .files import locked, write
from .situation import detect, plain

MAX_MOMENTS = 10
MAX_USES = 3
REST_DAYS = 7       # between two uses
STALE_DAYS = 60     # unused this long: dropped
MAX_WORDS = 12      # so the director's sentence around it stays under 20

HEADER = "# Moments\n\nDate | project | what happened | times used | last used\n\n"
_ROW = re.compile(r"- (\S+) \| ([^|]+) \| ([^|]+) \| used (\d+) \| last (\S+)")
_SHARED = ", shared"

# Too common to show that two sentences are about the same thing.
_COMMON = frozenset(
    "about after again all almost also always another any anything are back because been before being best better big both but came "
    "can come could day did does doing done don't down each even ever every everything few find first for from gave get give goes "
    "going gone good got great had has have hello help her here him his how i'm into its it's just keep kind know last later left less "
    "let like little long look made make many maybe mean month more morning most much must need never new next nice night nobody not "
    "nothing now off old once one only open other our out over own people place please put quite really right said same saw say second see "
    "set she should show since small some somebody someone something soon start still stop such sure take tell than thank thanks that "
    "that's the their them then there these they thing things think this those three time times today told tomorrow too took tried try "
    "turn turned two until use used very want wanted was way week well went were what what's when where which while who whole why will "
    "with won't work worked working works would year yes yesterday yet you your".split())


class MomentsError(ValueError):
    """The moments file has a line that cannot be read."""


@dataclass(frozen=True)
class Moment:
    day: date
    project: str
    line: str
    uses: int = 0
    last: Optional[date] = None
    shared: bool = False

    def __str__(self):
        return (f"- {self.day} | {self.project}{_SHARED if self.shared else ''} | {self.line} | used {self.uses}"
                f" | last {self.last or 'never'}")

    def idle(self, today):
        return (today - (self.last or self.day)).days

    def spent(self, today):
        return self.uses >= MAX_USES or self.idle(today) > STALE_DAYS

    def fits(self, project):
        return self.shared or self.project == project


def load(file):
    """Every moment, in file order. No file yet means none. Raises MomentsError with the line number."""
    try:
        text = Path(file).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError as err:
        raise MomentsError("moments file is not UTF-8 text") from err
    rows = []
    for number, row in enumerate(text.splitlines(), 1):
        if not row.startswith("-"):   # the heading, or a note the human left
            continue
        try:
            day, project, line, uses, last = _ROW.fullmatch(row.strip()).groups()
            moment = Moment(date.fromisoformat(day), project.removesuffix(_SHARED), line, int(uses),
                            None if last == "never" else date.fromisoformat(last), project.endswith(_SHARED))
        except (AttributeError, ValueError):
            raise MomentsError(f"moments line {number}: expected '- date | project | line | used 0 | last never'") from None
        if len(line.split()) > MAX_WORDS:
            raise MomentsError(f"moments line {number}: more than {MAX_WORDS} words")
        rows.append(moment)
    return rows


def _save(file, rows, today):
    """Write what is still alive, ten at most. The longest idle go first. Returns the dropped lines."""
    alive = [row for row in rows if not row.spent(today)]
    kept = sorted(alive, key=lambda row: row.idle(today))[:MAX_MOMENTS]
    write(file, HEADER + "".join(f"{row}\n" for row in rows if row in kept))
    return [row.line for row in rows if row not in kept]


def add(project, line, now, file, shared=False):
    """Remember one line, 12 words at most. Returns the lines that were dropped to make room."""
    project, line = " ".join(project.split()), " ".join(line.split()).rstrip(".")
    if not project or not line or "|" in project + line or project.endswith(_SHARED):
        raise ValueError("a moment needs a project and a line, without '|'")
    if len(line.split()) > MAX_WORDS:
        raise ValueError(f"a moment is {MAX_WORDS} words at most")
    with locked(file):
        rows = load(file)
        if any(row.project == project and row.line == line for row in rows):
            return []
        # The new one goes first in the sort, so a full file never drops what was just added.
        return _save(file, [Moment(now.date(), project, line, shared=shared)] + rows, now.date())


def _topics(text):
    words = re.findall(r"[^\W_]+(?:'[^\W_]+)*", plain(text).lower())
    words = [re.sub(r"'s$", "", word) for word in words]
    return {re.sub(r"(?<=[^s]{3})s$", "", word) for word in words if len(word) > 2 and word not in _COMMON}


def pick(project, text, now, file):
    """The moment that fits this message, or None. It only looks: call `used` when it was offered."""
    rows, today = load(file), now.date()
    if "humor" in detect(text).shift():   # bad news, annoyance or something costly
        return None
    topics = _topics(text) - _topics(project)
    best, best_score = None, (0, 0)
    for row in rows:
        rested = row.last is None or (today - row.last).days >= REST_DAYS
        if not row.fits(project) or row.spent(today) or not rested:
            continue
        shared_topics = len(topics & _topics(row.line))
        if shared_topics and (shared_topics, -row.uses) > best_score:
            best, best_score = row.line, (shared_topics, -row.uses)
    return best


def used(project, line, now, file):
    """Count one use. Returns False when the line is not there any more."""
    with locked(file):
        rows = load(file)
        for place, row in enumerate(rows):
            if row.line == line and row.fits(project):
                rows[place] = replace(row, uses=row.uses + 1, last=now.date())
                _save(file, rows, now.date())
                return True
    return False


def prune(now, file):
    """Drop what is worn out or stale. Returns the dropped lines."""
    with locked(file):
        rows = load(file)
        return _save(file, rows, now.date()) if rows else []
