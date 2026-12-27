# Personality engine

A small add-on that sits beside a chat assistant. Before a reply, the **director** gives at most two short directions, under 20
words together, or none. After it, the **meter** counts what came out. Python standard library only, no model, no network.

It never writes a dial, never blocks a reply, and keeps no state besides the files you name. No direction is the normal outcome.

## The two calls

From Python:

```python
from pathlib import Path
from engine import Config, direct, measure

config = Config(traits_dir=Path("traits"), readings_file=Path("state/readings.json"))
before = direct({"project": "demo", "dials": {"humor": 65}, "text": "is this a good idea?"}, config)
after = measure({"project": "demo", "reply": "Yes. Do it.", "offered": before["offered"]}, config)
```

From a shell: `python3 -m engine direct --config engine.json < input.json`, and the same for `measure`.

| `direct` reads | Meaning |
|---|---|
| `dials` | name to 0-100. Unknown names are ignored |
| `text`, `earlier` | the message, and a list of the few before it, to spot a repeated ask |
| `failed`, `costly` | true when the host knows it |
| `now` | ISO time, such as `2030-01-01T01:30`. Left out: late hour is not judged and no callback is offered |
| `rounds` | times it already argued this point |
| `no_swearing` | true is a hard off, whatever the casual dial says. Mentioned only after a recent reply swore |
| `project` | whose readings to use. Or pass `readings` directly |

It prints `directions`, `offered`, `situation`, `shift` and `problems`, and `moment` when a callback was offered. Pass `offered`
and `moment` on to `measure`, which reads those, `project`, `reply` and `now`, and prints `reading`, `kept` and `problems`.

## In a host such as a hook

1. Before the model runs: call `direct`, add the `directions` to the message, remember `offered` and `moment`.
2. After the reply: call `measure` in the background.
3. Log `problems` somewhere. They are the only sign that a file is broken.

The command always exits 0 and prints JSON. The host stores "no swearing", keeps it in its standing prompt and sends it each
time. The director does not repeat it, it only speaks up after a slip, and then last.

## How it decides

- A dial is a ceiling. Remarks and ideas are offered only while the last ten replies have room, and never twice in a row.
- With no readings the ceiling cannot be kept, so nothing is offered. Corrections need readings too.
- Wit belongs inside the answer, never as a line added at the end. Every direction that offers it says so.
- The words of a message count only when they describe a real act, failure or loss. "Delete the word hello" and "the joke failed"
  change nothing. The word lists are English and let borderline cases go, so send `failed` or `costly` when the host knows.
- Failure, annoyance, a repeated ask, a late hour or a costly action change one reply. Nothing carries over.
- Warmth is accepted and gives no directions yet, as nothing measures it.
- `traits_dir` is a check here: each dial sent needs a valid file. `traits.load(folder, dial).at(value)` gives the rule and examples.

Dry remarks and unasked ideas need a model. Give `Config` a function for `dry_remark` or `unasked_idea`, reply text in, True or
False out. Without one they read `null` and are listed under `unmeasured`, and an offer counts as used.

## Memory for jokes

Both files are optional. Without them the director offers a plain dry turn of phrase, as often as the dial allows.

**Reactions** (`reactions_file`, JSON, the last 50). The kinds are `callback`, `understatement`, `sarcasm` and `silly`.

```python
from engine import reactions
liked = reactions.heard(text)      # True, False, or None when the message is more than a reaction
if liked is not None:              # and only if the last reply had a joke: the engine cannot know that
    reactions.record("sarcasm", joke, liked, now, file)
reactions.lean(file)               # {"sarcasm": "towards"}
```

After five reactions to one kind, the majority leans the wording towards or away from it. A tie is no lean. The dial still
decides how often.

**Moments** (`moments_file`, markdown, ten lines at most), for callbacks. One line each, and yours to edit:

```
- 2030-01-01 | demo | The clock ran backwards for a day | used 0 | last never
```

- `moments.add(project, line, now, file, shared=False)`: 12 words at most. A full file drops the one longest unused, and returns it.
- `moments.pick(project, text, now, file)`: the one that shares a subject word with the message, or None. It only looks.
- `moments.used(project, line, now, file)` counts a use. `measure` calls it when given `moment`, so an offer counts as used.
- `moments.prune(now, file)` drops the worn out: three uses, or 60 days unused. `add` and `used` do it too.
- A moment rests seven days between uses, and stays in its project unless that reads `demo, shared`.
- Nothing is offered with bad news. The host must keep bad news, health, money and other people out of the file.

## Config file

```json
{"enabled": true, "traits_dir": "traits", "readings_file": "state/readings.json",
 "reactions_file": "state/reactions.json", "moments_file": "state/moments.md", "late_from": 1, "late_to": 6}
```

Every key is optional. Relative paths start at the file's own folder. A broken readings file gives no directions until the next
`measure`, which sets it aside as `.broken` and starts again. A broken reactions file gives none until the next `record`, which does
the same. A broken moments file gives none until you mend it, as it is your own writing: `problems` names the line.

## Switch it off

Set `"enabled": false`. It is read on every call, so the next reply is plain. Nothing is directed, measured or written.

## Tests

From the folder that holds `engine`: `python3 -m unittest discover -s engine/tests -t .`
