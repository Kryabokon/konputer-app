"""Parse trait files: a title, one line about the dial, then Low, Middle and High.

Strict on purpose. A bad file is refused with the line and the reason, never half read.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple

from .config import DIALS

LEVELS = ("Low", "Middle", "High")
MAX_RULE_WORDS = 60
FORBIDDEN = {"(": "a parenthesis", ")": "a parenthesis", "\u2014": "an em dash", ";": "a semicolon"}
HUMAN, REPLY = "> Human:", "> konputer:"


class TraitError(ValueError):
    def __init__(self, source, line, reason):
        super().__init__(f"{source}:{line}: {reason}")
        self.line, self.reason = line, reason


@dataclass(frozen=True)
class Level:
    rule: str
    examples: Tuple[Tuple[str, str], ...]   # (human, reply)


@dataclass(frozen=True)
class Trait:
    dial: str
    about: str
    levels: Dict[str, Level]

    def at(self, value) -> Level:
        return self.levels[band(value)]


def band(value) -> str:
    """Low under 34, Middle 34 up to 67, High from 67."""
    return "Low" if value < 34 else "Middle" if value < 67 else "High"


class _Lines:
    """The non-blank lines, one at a time, each with its number."""

    def __init__(self, text, source):
        self.source = source
        rows = text.splitlines()
        self.rows = [(n, row.strip()) for n, row in enumerate(rows, 1) if row.strip()]
        self.end = max(len(rows), 1)
        self.pos = 0

    def peek(self):
        return self.rows[self.pos] if self.pos < len(self.rows) else (self.end, None)

    def take(self, wanted, ok):
        number, row = self.peek()
        if row is None:
            raise TraitError(self.source, number, f"file ends, expected {wanted}")
        if not ok(row):
            raise TraitError(self.source, number, f"expected {wanted}, found {row[:40]!r}")
        self.pos += 1
        return number, row

    def value(self, prefix, clean=True):
        """The text after a prefix such as 'Rule:'. Must not be empty."""
        number, row = self.take(f"'{prefix}'", lambda r: r.startswith(prefix))
        text = row[len(prefix):].strip()
        if not text:
            raise TraitError(self.source, number, f"'{prefix}' is empty")
        if clean:
            for char, name in FORBIDDEN.items():
                if char in text:
                    raise TraitError(self.source, number, f"'{prefix}' line has {name}")
        return number, text


def parse(text, dial, source="trait") -> Trait:
    lines = _Lines(text, source)
    title = f"# {dial.capitalize()}"
    lines.take(f"title '{title}'", lambda r: r == title)
    _, about = lines.take("one line about the dial", lambda r: not r.startswith(("#", ">", "Rule:", "Example:")))
    levels = {}
    for name in LEVELS:
        heading, _ = lines.take(f"'## {name}'", lambda r: r == f"## {name}")
        number, rule = lines.value("Rule:")
        if len(rule.split()) > MAX_RULE_WORDS:
            raise TraitError(source, number, f"rule has {len(rule.split())} words, limit {MAX_RULE_WORDS}")
        examples = []
        while lines.peek()[1] == "Example:":
            lines.take("'Example:'", lambda r: True)
            _, human = lines.value(HUMAN, clean=False)
            _, reply = lines.value(REPLY)
            examples.append((human, reply))
        number, row = lines.peek()
        if row is not None and not row.startswith("## "):
            raise TraitError(source, number, f"expected 'Example:' or the next level, found {row[:40]!r}")
        if not 2 <= len(examples) <= 3:
            raise TraitError(source, heading, f"{name} has {len(examples)} examples, needs 2 or 3")
        levels[name] = Level(rule, tuple(examples))
    number, row = lines.peek()
    if row is not None:
        raise TraitError(source, number, f"nothing may follow High, found {row[:40]!r}")
    return Trait(dial, about, levels)


def load(folder, dial) -> Trait:
    """Read one dial's file. Raises TraitError for bad content, OSError when it cannot be read."""
    if dial not in DIALS:
        raise ValueError(f"unknown dial {dial!r}")
    path = Path(folder) / f"{dial}.md"
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as err:
        line = err.object[:err.start].count(b"\n") + 1
        raise TraitError(path.name, line, "not UTF-8 text") from err
    return parse(text, dial, path.name)
