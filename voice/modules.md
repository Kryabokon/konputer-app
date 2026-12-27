# Modules: markers for the phone

A module hangs under the reply it is written in (a timer, the task list, live dials, a drawing).
Write each marker on its own line. It is never spoken and never shown as text; the app draws it.

## Markers

- `[[mod:timer 2m]]`: a countdown under this reply. Also `90s`, `1h`, `1m30s`. (Saying "wait two
  minutes" in a reply still starts one too.)
- `[[mod:tasks set: First thing; Second thing; Third thing]]`: a new task list for this session,
  at most 12 items, short lines. Replaces the old list. It lives in the lists panel behind the strip's
  first section, not under the reply; its open count shows on the strip.
- `[[mod:tasks done: 1, 3]]`: tick items by number (1 = first) as they finish.
- `[[mod:tasks doing: 2]]`: the items being built now (they fill and breathe); a later `done` ticks them.
- Holding a line in the panel takes it off the list.
- The list is this session's own and temporary: the batch, collecting the app changes waiting
  on one confirm, not the project's to-do list (that is `context/next.md`).
- `[[mod:tv]]`: the projector's volume dial, live.
- `[[mod:sound path/in/project.wav | Name]]`: one sound as its wave, several stack up. Tap plays, drag jumps. WAV, MP3, OGG, M4A. The
  file must be one the project lists: `reports/sounds/` works, an ignored folder such as `sandbox/` does not.
- `[[mod:brains]]`: the sockets, who answers here, live. The same ones as in a held project.
- `[[mod:signin]]`: Claude Code's own login: a button for its page, a box for the code. Shows by itself under a reply that says Claude
  is signed out, or by saying "sign in to Claude".
- `[[mod:dials]]`: the seven tone dials, live. `[[mod:dials humor detail]]`: only those.

## Multi-pick

- List lines starting `[[pick+]]` are tapped on and off; the message's `[[pick]] Confirm` sends only the
  lit ones (none lit = all). For a batch proposal: one `[[pick+]]` per item, then `[[pick]] Confirm`.
- Without a button the app adds its own Send: it shows from the first line, wakes when the reply is
  complete and something is lit, and sends only that. Do not count on
  it for an app change, only Confirm opens those. Every such list also ends in "Answer in my own words".

## Drawings (a "pic" module under the reply)

- Small picture: lines starting `[[px]]`, one row of pixels each, `#` lit, `+` dim, `.` off, all rows
  the same width, at most 32.
- A flow: consecutive list lines starting `- [[box]]`, drawn as boxes joined by arrows.
- A diagram with branches: lines `[[edge]] A > B: label` (label optional), one connection each,
  short names, at most a dozen boxes.

## Adding a module

One entry in `MODULES` in `voice/app/app.js`, one line here, one icon in `app.css`
(`.mod[data-mod="name"]`). Check: write the marker in a reply, see it under the reply, reload, see it
again in the same place.
