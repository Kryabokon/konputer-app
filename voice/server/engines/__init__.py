"""The AI plug (notes/fresh-start-plan.md): one file per way of talking to an AI program, all with the same shape.

A Turn is one run of the AI in one folder. Turn.proc is its process, for the cancel button. events(limit) yields, as they come:

  ('words', text)                    a piece of the answer
  ('think', text)                    a piece of its thinking
  ('tool', name, input)              what it does, in Claude Code's words (Read, Edit, Write, Bash, Grep, WebFetch)
  ('helper', id, kind, what)         a sub-agent begins, ('helper done', id, what) and ends
  ('limits', dict)                   how much of the plan is used, where the program tells
  ('ask', Ask)                       it may not go on without a yes: Ask.answer('allow' or 'reject')
  ('asked', Ask)                     that question is over
  ('result', text, chat id)          the whole answer once more, and the id to go on with
  ('late',)                          the limit is over: the run goes on alone and nobody listens any more

finish() -> (state, detail) after the last event: ok, cancelled, refused (you said no, or detail names a tool we never allow), lost (that chat is gone) or failed.
"""
from . import acp, claude

ENGINES = {'claude': claude.Turn, 'opencode': acp.OpenCode}
DEFAULT = 'claude'


def pick(name: str) -> str:
    """A known engine's name. Anything else is the default: a typing mistake must not leave the phone without an answer."""
    return name if name in ENGINES else DEFAULT


def selftest():
    claude.selftest()
    acp.selftest()
    assert pick('opencode') == 'opencode' and pick('') == pick('x') == 'claude'
    print('engines: claude and acp ok')
