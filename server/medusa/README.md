# Medusa

Medusa runs a room full of talking heads: ESP32 robot heads (the firmware is in
`../../firmware`) and virtual ones drawn in a browser on the Stage. You talk,
and they answer, talk to each other, act out scenes, look things up, join a
Google Meet, or tell you what they think of a photo.

A head streams its mic over a WebSocket (`/ws`, port 8765). The server works
out when someone has finished speaking, then with `--ai`:

    speech-to-text  ->  chat model (Cohere or OpenRouter)  ->  OmniVoice TTS  ->  back to the head

It runs on your own computer (Linux or WSL2 with an NVIDIA GPU, or an Apple
silicon Mac). Heads on the same WiFi find it by themselves over mDNS, and the
config page is at **http://localhost:8080**, open only on that computer until
you choose otherwise (see [Who can reach it](#who-can-reach-it)). A Cloudflare
tunnel, for heads away from home, is optional. The head-to-server protocol is in
[`../../docs/server-spec.md`](../../docs/server-spec.md).

```
server/          server.py (entry point), pipeline.py, room.py, web.py, headprint.py,
                 fake_device.py, dryrun.py, settings.json, personas/, voices/, recordings/, web/
run.sh           sets up .venv and a key the first time, then starts the server
cloudflare/      config.example.yml, access.md
requirements*.txt
```

## Quick start (Mac or Linux)

On an Apple silicon Mac, or Linux / WSL2 with an NVIDIA GPU (driver 570 or
newer, on the Windows side for WSL2; `nvidia-smi` should work in the shell),
with Python 3.10 to 3.13:

```bash
git clone https://github.com/benrules2/Egg-Town-Animatronics.git egg-town-animatronics
cd egg-town-animatronics/server/medusa
./run.sh
```

The first time, `run.sh` makes `.venv` and installs `requirements-mlx.txt` on a
Mac or `requirements-cuda.txt` elsewhere (a few GB), then asks for an API key.
It installs again by itself when the requirements change after a `git pull`.
The first start also downloads OmniVoice (about 3.3 GB) into
`~/.cache/huggingface`. It's ready when it prints
`Medusa is ready: http://localhost:8080`.

`--ai` needs `COHERE_API_KEY` or `OPENROUTER_API_KEY`, kept in `server/.env`.
`run.sh` asks which one you have when neither is set (Cohere, OpenRouter, or
none for now), checks the key and saves it. With none, the server shows a form
for it in the browser at http://localhost:8080 instead.
- **Cohere** (`COHERE_API_KEY`): Command A+ replies, and Cohere Transcribe for
  speech-to-text off a Mac.
  `COHERE_CHAT_MODEL` makes another Cohere model the default (with
  `COHERE_CHAT_MODEL_LABEL` for its name on the config page, and
  `COHERE_CHAT_MODEL_SEES=1` if it takes pictures).
- **OpenRouter only** (`OPENROUTER_API_KEY`, no Cohere key): replies from GLM
  4.7 Flash (GLM 5.3 Flash when there's a picture; change them with
  `OPENROUTER_MODEL` / `OPENROUTER_VISION_MODEL`), and speech-to-text locally.
- **Both**: Cohere by default, and any character can pick an OpenRouter model
  on the config page. OpenRouter also powers printing new heads.

Speech-to-text (`--stt`); with no flag it picks one that works on your machine:

| `--stt` | What | Where | Default when |
|---|---|---|---|
| `local` | Parakeet, on the Mac (free, ~0.1 s) | Apple silicon | on a Mac |
| `cohere` | Cohere Transcribe (API) | anywhere, needs `COHERE_API_KEY` | not a Mac, Cohere key set |
| `whisper` | Whisper via faster-whisper (free): `large-v3-turbo` on an NVIDIA GPU, `small.en` on the CPU; `WHISPER_MODEL` to change | anywhere (in `requirements-cuda.txt`; on a Mac `pip install faster-whisper`) | not a Mac, no Cohere key |

Optional: `TAVILY_API_KEY` (web search) and the People settings described in
`server/people.py`. `.env` is gitignored.

On a Mac, OmniVoice runs through MLX and speech-to-text locally (Parakeet).
On Linux, check the GPU is visible with
`.venv/bin/python -c "import torch; print(torch.cuda.is_available())"`.

Useful flags: `--save` (keep utterances in `server/recordings/`), `--no-mdns`,
`--voice-steps 32` (better, slower voice), `--help` for the rest.

## Who can reach it

Out of the box:

- **Heads** connect on port 8765 from anywhere on your network (that's how
  they find it).
- **The config page and Stage** are on `http://localhost:8080`, on this
  computer only. The page has no login of its own, so this keeps the rest of
  the network out.

To use the page from a phone or another computer (for example to record a voice
on a phone, which gets the HTTPS page on port 8443), start it with
`--web-host 0.0.0.0`. Everyone on your network then gets in as an admin, so only
do that on a network you trust. To reach it from outside, use the Cloudflare
tunnel below, which logs people in with Cloudflare Access.

## Running it as a service (optional)

```bash
pm2 start ./run.sh --interpreter bash --name medusa
pm2 save                 # remember it
pm2 startup              # start pm2 (and medusa) at boot
pm2 logs medusa          # follow the log
pm2 restart medusa       # after pulling changes
```

Don't also start `./run.sh` by hand while pm2 runs it: the ports are taken.

## The pages

- `/` is the config page:
  - **Home**: what's running, quick ways to start something, and a setup checklist.
  - **Show**: the scenario (a saved setup per demo), who's on, scenes, scripts, conversation settings, Google Meet,
    and showing them a photo or link.
  - **Characters**: names, personalities, voices and faces; print a face for a physical head.
  - **Voices**: clone a voice, the default voice and its quality, and try a line.
  - **Heads**: the physical heads, their characters, servo and room calibration, and blinking.
  - **People**: who may log in (through Cloudflare Access), as an admin or a guest.
  - **Server**: the live log, who's connected, and what's healthy.
- `/stage` is the Stage: virtual heads, animated in the browser, joining the room
  through its speakers and (optionally) its mic.
- `/stage?camera` is the camera extra: no heads, just a phone's rear camera, its latest
  frame (every 15 seconds) shown to every head whose model can see, every ~5 lines.

## Script mode

Paste a script and the heads act it out word for word, each in their own voice.

- **Show → Act out a script**: write each line as `NAME: what they say` (or screenplay
  style, the name in capitals on a line of its own). A line of its own in (brackets) is a
  stage direction and is skipped; in a line, "(laughs)" becomes a laugh and other
  directions are dropped.
- **Cast it** decides who plays what: a role named for a head or its character goes to it,
  the chat model gives the rest to whichever head suits them (a head can play two parts
  when there are more roles than heads, though not two that talk to each other if it can
  help it). Change any role in its dropdown, including to **Human**.
- A **Human** role (and any role called "You", "Me" or "Human" to begin with) is a
  person's: the heads stop at that line, the page shows it as a cue, and once someone has
  said it into a mic (half its words, or its last few; a long line can come in bits) they
  carry on. The line after it is made while they say theirs, so the heads come back in
  quickly. **Next line** skips a cue. Say "cut" or "stop", or press **End script**, to end it.
- Each line said, and what a person said for theirs, goes to `server/script-log.jsonl`.
- Try the casting text-only: `python dryrun.py script myscript.txt --heads ivy theo`
  (`--human You` to give a role to a person).

## Interview mode

A talk show instead of free-running banter: one head hosts and always drives, and the
others are guests who speak only when the host calls on them. After every guest line it's
the host's turn again.

- Copy `server/interview.example.json` to `server/interview.json`. Set the host's character
  (and optionally a different `voice`), and write a card for each guest: `premise`,
  `promoting`, and a `hidden_reveal` they give up only after the host has pressed them twice
  (with `skeptical_repeat` or `literal_followup`).
- The `rundown` is the show's beats in order (intro, guest 1's promo, digging into guest 1,
  bringing in guest 2, guest 2's premise, a bit, plugs, sign-off), each with a budget of host
  turns. Each host turn the host's model returns `{"move", "next_speaker", "line"}`, picking
  one of `skeptical_repeat`, `literal_followup`, `word_correction`, `callback` or `steamroll`
  (which moves on to the next beat early).
- Start it from **Show → Interview**. **Demo** (or `"demo": true`) runs the short rundown:
  the host asks the visitor in front of the heads their name and job, then has a guest
  react to the answer. Say "cut" to have the host sign off.
- While a guest talks, the host reacts the way a listener does: a laugh, an "mm", "yeah",
  "okay" or a surprised "oh", picked with its next move (or none) and said over the guest's
  line, at a sentence break, or over the punchline for a laugh. The other guests react too
  (see below). `"reactions": false` turns that off for the show.
- Each turn's beat, move and reaction go to the log and to `server/interview-log.jsonl`, so you can
  see which moves land.
- Try a show text-only, with no heads: `python dryrun.py interview` (`--demo --visitor
  "I'm Pat, a dentist"`; `--config` to try another file).

### Listening reactions

Outside a show too, heads that aren't talking react to the one that is: a laugh, an "mm",
"yeah", "okay" or "oh", said over the line (Show → Conversation → "Listeners react").
The small judge model picks one (or none) for each listener as soon as the line's text is
ready, while it still plays; background "mm"s are thinned out at random, and at most two
listeners react to one line. Each line's picks are in the log (`listening to ...`), and
`python dryrun.py chat "..." --reactions` shows them text-only.

## Smoke test without AI

Two terminals:

```bash
.venv/bin/python server/server.py --port 18765 --web-port 0 --web-https-port 0 --no-mdns   # replies with beeps
.venv/bin/python server/fake_device.py ws://localhost:18765/ws                            # pretends to be a head
```

(Its own port and no pages, so it doesn't clash with a running server.) `fake_device.py`
should print `audio_start`, `audio_end` and `got 21120 bytes (0.66s audio)`.
That's the WebSocket path working with no GPU or keys involved.

## Cloudflare Tunnel

Optional: for heads and browsers away from your network. (Also needed on WSL2
with its default NAT networking, which doesn't pass mDNS or inbound LAN
connections through; or switch WSL2 to mirrored networking.) You need a domain
on Cloudflare:

```bash
cloudflared tunnel login                  # pick the domain in the browser
cloudflared tunnel create medusa          # prints the tunnel ID, writes its credentials .json
cloudflared tunnel route dns medusa head.example.com
cloudflared tunnel route dns medusa medusa.example.com
cp cloudflare/config.example.yml ~/.cloudflared/medusa.yml
$EDITOR ~/.cloudflared/medusa.yml         # tunnel ID, credentials path, hostnames
cloudflared tunnel --config ~/.cloudflared/medusa.yml run medusa
```

The head hostname goes to `http://localhost:8765` and the page's hostname to
`http://localhost:8080`; the Stage's own socket, `/stage-ws` on the page's
hostname, goes to `http://localhost:8765` too. Run it as a systemd service to
keep it up.

Before using it, put both hostnames behind **Cloudflare Access**, following
[cloudflare/access.md](cloudflare/access.md): a service token (Service Auth) for
the head hostname and an email login for the page. Access is the only login
the page has. Heads connect with `wss://` and the `CF-Access-Client-Id` /
`CF-Access-Client-Secret` headers; test the head hostname with `fake_device.py`
as shown in access.md.

## What's been tested

In use: WSL2 (Ubuntu) on an RTX 3060, with the PyTorch backend on CUDA and
Cohere Transcribe. Earlier, on an Apple silicon Mac: the plain stub with
`fake_device.py`, `--ai` with the MLX backend, and the PyTorch backend on
Apple's MPS. `setup.ps1` and `run.ps1` are from a native-Windows setup that
was never used.
