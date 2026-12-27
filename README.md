# konputer

Early, and made by one person for their own use first. Tested on Linux only.

Talk to an AI on your own computer from your phone or a browser. You speak or type, konputer passes it to Claude Code or OpenCode in the
project you chose, and the answer comes back as text and speech. If a Claude Code session is open on the computer, the phone joins that
same conversation.

It is one small server and one web page. There is no konputer cloud, no account and no usage reporting.

## What it needs

- Linux, with Python 3 and tmux.
- One AI program, set up by you. **Claude Code** if you have a Claude plan, or **OpenCode** for a key of another AI or an AI on this computer.
  With both here, Claude Code answers unless you say `--ai opencode`. The same flag changes it later. OpenCode is the newer of the two here:
  tested with one local model, not yet with a cloud key.
- For voice: about 150 MB of speech model and some Python packages, which the installer fetches.
- For a phone at home: openssl. For a phone anywhere: Tailscale.

## Install

    curl -fsSL https://github.com/Kryabokon/konputer-app/releases/latest/download/get | sh

It asks nothing: it puts konputer in `~/konputer`, with a `projects` folder inside, for typing only, and ends with a link that works once.
On a home network it opens a door there, which every visitor needs a key for. For this computer only: `| sh -s -- --where here`.
The same line updates it and keeps your projects, settings and history. Want to read it first? It is `tools/package/get.sh`.

Prefer to choose yourself? Get this folder and run:

    voice/install.sh --check     looks, changes nothing, and names what is missing
    voice/install.sh             asks at most five things, installs, and proves that it answers

It never uses sudo. If your system lacks something, it prints the command and you decide. At the end you get a link that works once.

**The microphone:** browsers give a page the microphone only over https, or on the same computer. The installer's "home" and
"anywhere" choices both use https. At home the certificate is made on your computer, so the browser warns you the first time.

    voice/install.sh --pair              a new link for a phone
    python3 tools/package/doctor.py      says in plain words what is wrong
    voice/install.sh --uninstall         removes it, and keeps your settings and history

No systemd? Add `--no-service`. The server then starts once, in the background, and does not come back after a restart: run the same
command again.

## What it can do to your computer

Read this before you install.

- **It acts as you.** Whatever you say goes to Claude Code or OpenCode, which can read and change your files and run commands with your rights.
- **Who can use it:** anyone with the key, or with a phone that was paired. All devices share one key. If you lose a phone, put a new
  `COMMS_TOKEN` in the settings file, restart the service and pair your other devices again.
- **Permissions:** a new install uses `PHONE_PERMISSIONS=default`. The phone's own conversation then follows Claude Code's normal rules, and what
  would need your yes is refused, because nobody is at the keyboard. `bypassPermissions` removes that protection. One misheard sentence can then
  delete something. OpenCode shows you a question before it edits or runs anything, and cannot leave the project folder with its own tools.
- **An open session is different.** When the phone joins a session on the computer, that session's own permission mode counts.
- **Who can reach it:** only this computer, until you choose "home" or "anywhere". Never open it to the internet.
- **What leaves your computer:** what you say, as text, and what the AI reads for it, go to the company behind it: Anthropic with Claude Code. An AI on
  this computer sends nothing. The recording itself is turned into
  text on your computer. If you add a key for another AI service, text can go there too. Your browser or phone may use its maker's own
  speech service when it reads aloud.
- **What it keeps:** the conversation, notes and logs in `~/.local/state/comms`, and your settings and key in `~/.claude/comms.conf`. Both
  stay when you uninstall.

## License

MIT, see `LICENSE`. The optional reading voice uses Piper (GPL-3), and its training data has a research licence. Neither is included here.
The end of a spoken turn is detected with Smart Turn by pipecat-ai (BSD-2-Clause), which is downloaded, not included.
