"""Read the moment from plain inputs: the message, flags from the host, a clock. No model.

Only an actual costly act, failure or loss counts, not a message that merely has "delete" or "failed" in it. A wrong hit nags,
and the host can pass `failed` or `costly` when it knows better, so a borderline case is let go.
"""
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Optional


@dataclass(frozen=True)
class Situation:
    failed: bool = False
    annoyed: bool = False   # annoyed, or the same ask twice
    late: bool = False
    costly: bool = False

    def names(self):
        return [name for name in ("failed", "annoyed", "late", "costly") if getattr(self, name)]

    def shift(self):
        """What moves for this reply only. The dials themselves are never touched."""
        moves = {}
        if self.failed or self.annoyed or self.costly:
            moves["humor"] = "off"
        if self.failed or self.costly:
            moves["directness"] = "up"
        if self.annoyed or self.late:
            moves["detail"] = "down"
        return moves


def _any(*patterns):
    return re.compile("|".join(patterns), re.I)


# Things whose loss hurts. Deleting a word or a button is ordinary editing, so it is not here.
_VALUABLE = (r"(?:files?|folders?|director(?:y|ies)|back-?ups?|databases?|photos?|pictures|videos?|recordings?|notes?|emails?|messages"
             r"|contacts|calendars?|accounts?|projects?|repos?|repositor(?:y|ies)|branch(?:es)?|commits|history|logs?|data"
             r"|documents?|dis[kc]s?|drives?|partitions?|servers?|phone|tablet|laptop|computer|chats?|work|apps?)\b")
# "the photos button" is a button, and "from the menu" is editing too.
_ON_SCREEN = (r"(?:words?|letters?|lines?|sentences?|paragraphs?|commas?|dash(?:es)?|spaces?|titles?|headings?|labels?|captions?"
              r"|text|buttons?|icons?|tabs?|bars?|menus?|pages?|screens?|lists?|colou?rs?|borders?|section|column|row|names?)\b")
_THING = (r"(?:everything(?! (?:after|before|below|above|between))\b"
          rf"|(?:(?!{_ON_SCREEN}|by\b|from\b|about\b)[\w'-]+ ){{0,4}}{_VALUABLE}(?! {_ON_SCREEN}))"
          rf"(?!.{{0,80}}\b(?:from|in|on) (?:the|this|that) (?:\w+ )?{_ON_SCREEN})")
# An act is asked for or announced: the verb opens the clause, or follows one of these. So "how do I", "is it worth" and
# "never" do not count.
_ACT = (r"(?:^|[.!?;:,\n]\s*)(?:(?:yes|yeah|ok|okay|hey|please|then|and|so|now|just|also|go ahead(?: and)?|go"
        r"|(?:can|could|will|would) you|you can|i want you to|i need you to|let's|i'll|i will|i'm (?:going|about) to"
        r"|i am (?:going|about) to)[ ,]+)*")
_COUNT = r"(?:the|a|an|this|these|it|them|one|two|three|four|five|six|ten|\d+|another|both|that one)\b"
_COSTLY = _any(
    rf"{_ACT}(?:permanently )?(?:delete|erase|wipe|purge|remove|destroy|overwrite) {_THING}",
    rf"{_ACT}uninstall \w+",
    rf"{_ACT}(?:buy|purchase) {_COUNT}",
    rf"{_ACT}order {_COUNT}(?!.{{0,80}}\bby\b)",
    rf"{_ACT}(?:place the order|pay (?:for )?(?:{_COUNT}|my\b)|(?:send|transfer) (?:the )?(?:money|payment|[$€£]?\d+ ?(?:dollars|euros|pounds)))",
    rf"{_ACT}force.push\b",
    rf"{_ACT}(?:(?:factory|hard) reset|reset .{{1,30}}\bfactory settings|cancel (?:\w+ ){{1,3}}(?:subscription|account|contract|policy))\b",
    rf"{_ACT}(?:drop|truncate) (?:\w+ ){{1,3}}(?:table|database)\b",
    rf"{_ACT}(?:format (?:\w+ ){{1,3}}(?:dis[kc]|drive|card|stick|partition)|empty the (?:trash|bin))\b",
)

_OWN = r"(?:it|that|this|everything|(?:the|my|our|your) (?:[\w'-]+ ){0,2}[\w'-]+)"
_HAS = r"(?: (?:has|have|just|already|also))*"
_FAILED = _any(
    rf"\b{_OWN}{_HAS} (?:failed|crashed)(?=$|[.,!?;\n]| (?:again|twice|on|with|to|at|because|during|last|this|and|halfway|today|yesterday|after|while|when)\b)",
    r"\bwhy (?:did|does|do|has|is|are) .{1,40}\b(?:fail(?:ed|ing)?|crash(?:ed|ing)?|broken?|stop(?:ped)? working)\b",
    r"\bit(?:'s| is) (?:broken|failing|crashing|corrupted)\b",
    r"\b(?:it's|it is|(?:the|my|our) (?:[\w'-]+ ){1,3}(?:is|are)) down(?=$|[.,!?;\n]| (?:again|since|for)\b)",
    r"\b(?:the|my|our) (?:[\w'-]+ ){1,3}(?:is|are|got) (?:broken|corrupted)\b(?! (?:into|up|down))",
    r"\b(?:my|our) (?!headache|pain|cold|fever|stress|worr|doubt)(?:[\w'-]+ ){1,3}(?:is|are|got|was|were) (?:gone|lost|deleted|missing|stolen|rejected)\b",
    rf"\bthe (?:[\w'-]+ ){{0,2}}{_VALUABLE} (?:is|are|got|was|were) (?:gone|lost|deleted|missing|stolen)\b",
    r"\blost (?:everything|all (?:my|our|the|of)|(?:my|our) (?!train|mind|way|count|interest|weight|place|temper|patience|focus|voice|touch|appetite|breath))",
    rf"\b(?:you|it)(?: have| has|'ve)?(?: just)? (?:deleted|erased|wiped|overwrote) (?:my|our|{_THING})",
    r"\b(?:deleted|erased|wiped|overwrote|removed) .{0,80}\b(?:by (?:mistake|accident))\b",
    r"\baccidentally (?:deleted|erased|wiped|overwrote|removed)\b",
    r"\b(?:doesn't|does not|didn't|did not|stopped) work(?:ing)?\b(?! (?:together|for (?:me|us))\b)",
    r"(?<!i'm )(?<!i am )(?<!we're )(?<!we are )(?<!he's )(?<!she's )\bnot working\b(?! (?:together|for (?:me|us))\b)",
    r"\b(?:got|get|getting|gives?(?: me)?|throws?|there's|there is) an? (?:\w+ )?error\b",
    r"\b(?:they|these|those|[\w'-]+(?<!')s) don't work\b(?! (?:together|for (?:me|us))\b)",
    r"\bkeeps (?:crashing|failing)\b",
    r"\bcrashed (?:my|our|the)\b",
    r"\b(?:my|our|the) (?:[\w'-]+ ){1,3}(?:disappeared|vanished|got cancell?ed)\b",
    r"\bpassed away\b",
    r"\b(?:my|our) (?:[\w'-]+ ){1,3}(?:died|broke)\b(?! (?:down laughing|laughing|the ice|even))",
    r"\bi (?:just )?(?:got|was) (?:fired|laid off|rejected)\b",
)
# In the same clause, these make it a supposition, a wording, or a joke that fell flat.
_NOT_REAL = _any(
    r"\b(?:if|unless|whether|in case|whenever|imagine|suppose|pretend|would|should|might|could|never|nothing|says?|called|rename)\b",
    r"\b(?:words?|label|text|title|button|icon|badge|colou?r|jokes?|pun|puns|remark|punchline|humou?r|movie|film)\b",
)
_OVER = re.compile(r"\b(?:works? (?:now|again)|working (?:now|again)|(?:all|is|it's|got) fixed)\b", re.I)
_QUOTED = re.compile(r"[\"\u201c][^\"\u201c\u201d\n]*[\"\u201d]")

_ANNOYED = _any(
    r"\b(?:ugh|argh|ffs|wtf)\b",
    r"\bfor (?:fuck|god|christ|heaven)'?s'? sake\b",
    r"\b(?:i|i've|i have) (?:already |just )?(?:told|asked|said) (?:you|that|this)(?: \w+)? (?:already|twice|before|again)\b",
    r"\bi(?:'ve| have)? already (?:told you|asked (?:you|that|this)|said (?:that|this|so|no|it))\b",
    r"\bnot what i (?:asked|said|meant|wanted)\b",
    r"\bhow many times (?:do|must|have|should) i\b",
    r"(?:^|[.!?,]\s*)(?:please |just )?stop (?:doing|saying|asking)\b",
    r"\b(?:this|that|it|you)(?:'s| is|'re| are) (?:\w+ )?(?:useless|ridiculous|annoying|frustrating)\b",
    r"\bso (?:annoying|frustrating)\b",
    r"(?<!i'm )(?<!i am )\bstill (?:not(?! (?:sure|certain|convinced|decided))|broken|wrong|doesn't|does not|isn't|failing)\b",
    r"\?[?!]",
)
_SHOUTING = re.compile(r"\b[A-Z]{2,}(?:[ ,]+[A-Z']{2,}){2,}\b")
_FILLER = frozenset(
    "a an the i you it is are was to of in on for and or my me we do does did can could would please "
    "that this with again just so ok okay hey now".split())


def plain(text) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'")


def _content(text):
    return {w for w in re.findall(r"[^\W_]+(?:'[^\W_]+)*", plain(text).lower()) if w not in _FILLER}


def repeated(text, earlier: Iterable[str]) -> bool:
    """The same ask as an earlier message, give or take filler. Short ones such as "go ahead" are said often and never count."""
    now = _content(text)
    if len(now) < 3:
        return False
    return any(len(now & then) / len(now | then) >= 0.75 for then in map(_content, earlier))


def is_late(now: Optional[datetime], start: int, end: int) -> bool:
    if now is None or start == end:
        return False
    if start < end:
        return start <= now.hour < end
    return now.hour >= start or now.hour < end


def _went_wrong(text) -> bool:
    """A failure or loss that happened, judged clause by clause."""
    if _OVER.search(text):
        return False
    for hit in _FAILED.finditer(text):
        clause = max(text.rfind(mark, 0, hit.start()) for mark in ".,!?;\n") + 1
        if not _NOT_REAL.search(text[clause:hit.end()]):
            return True
    return False


def detect(text="", failed=False, costly=False, earlier=(), now=None, late_from=1, late_to=6) -> Situation:
    text = plain(text)
    said = _QUOTED.sub(" ", text)   # a quoted wording is not the event itself
    return Situation(
        failed=bool(failed or _went_wrong(said)),
        annoyed=bool(_ANNOYED.search(text) or _SHOUTING.search(text) or repeated(text, earlier)),
        late=is_late(now, late_from, late_to),
        costly=bool(costly or _COSTLY.search(said)),
    )
