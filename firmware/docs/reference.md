# Head firmware: reference

Animatronic talking head on an M5Stack Atom Echo (ESP32-PICO-D4). It streams
mic audio to a server (`../server/`), which decides when you have
finished speaking and streams a spoken reply back. The jaw flaps along with
the audio and the eyes blink. A short tap on the button makes the
extreme-emotion eyes.

(The Bluetooth speaker mode is gone: dropping it made room for two firmware
slots, so heads can be updated over WiFi.)

- `atom/`: the Atom Echo firmware (PlatformIO project; code in `atom/src/`)
- `s3/`: the same firmware for the custom echo-s3 board (see its README)
- `.env`: build settings shared by both (copy `.env.example`)
- `../server/starter/`: minimal server to build your own from (echo, beep, or your STT/brain/TTS)
- `../server/medusa/`: the full server (speech-to-text, characters, voices, the Stage)
- `../docs/server-spec.md`: the head-to-server protocol
- `experiments/`: side projects, e.g. `pumpkin-eyes/` (LED eyes on an Atom Echo)

## Status LED

| Colour | Meaning |
|---|---|
| yellow | WiFi setup hotspot is open |
| red | joining WiFi |
| orange | on WiFi, looking for the server |
| green | connected to the server; talk to it |
| purple | updating over WiFi |

## WiFi setup (and moving house)

No credentials are compiled in. When the head can't join a saved network, it
opens a hotspot called **Robo Head Setup**:

1. Join it from your phone. A setup page pops up; if not, browse to 192.168.4.1.
2. Pick your network and enter its password.
3. Leave **Server address** blank to find the server automatically. To use a
   fixed host instead, enter it, e.g. a cloud server.

To redo setup while the old network is still in range, **hold the button while
powering on** (keep holding until the LED goes yellow). If nobody finishes
setup within 5 minutes, the head reboots and tries the saved network again.

## Away from home (Cloudflare tunnel)

The head looks for a server on the LAN first. If nothing answers within 15 s
and a tunnel is set, it connects to `wss://<tunnel host>/ws` with a Cloudflare
Access service token. If the tunnel drops, it checks the LAN again before going
back to the tunnel. A fixed server address, if set, still comes first.

For testing the tunnel at home, `TUNNEL_FIRST` in `atom/src/config.h` (and `s3/src/config.h`) flips the
order: tunnel first, LAN only if the tunnel won't connect within 15 s.

Set the tunnel either way:

- **When flashing:** copy `.env.example` to `.env` (gitignored) and fill it in.
  `load_env.py` builds the values in, and the head saves them the first time
  it boots a build whose values changed (so a new token only needs a reflash).
  They end up in the `.bin`, so don't share builds.
- **On the setup page:** fill in the tunnel host, client ID and secret. These
  override the flashed values until a build with a changed `.env` is flashed. The secret is shown only as set or not set:
  leave it blank to keep it, or enter `-` to clear it.

## Running the starter server

From the repo root:

```bash
cd server/starter
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python server.py --echo --save recordings
```

It announces itself on the LAN (mDNS `_robohead._tcp`), so the head finds it
on its own. On macOS, allow Python through the firewall if asked.

## Printing a new head

With the full server (`../server/medusa`), the config page has a **Print a new head** section. Upload any
photo of someone facing the camera. Gemini cuts out just the head (through
OpenRouter, which needs `OPENROUTER_API_KEY`, in `server/medusa/server/.env`).
Drag the box over the eyes, then generate closed and surprised versions of
them, or upload your own. You get a PDF with the face (eye window marked) and
the eye strip as one rectangle of four frames. The strip rolls around a toilet
roll tube, and the tube's diameter sets the scale: each frame is a quarter of
its circumference. Print at 100% and check the 50 mm ruler before gluing it to
cardboard.

## Flashing

Over USB (needed once per head for the two-slot layout, and for new boards), from `atom/`:

```bash
pio run -t upload && pio device monitor
```

Over WiFi, once a head runs this firmware and is on the same network:

```bash
pio run -e ota -t upload --upload-port robo-head-xxxx.local   # or its IP
```

Each head is named `robo-head-` plus the last 4 hex digits of its MAC (shown on
the serial log at boot). Updates need `ROBOT_HEAD_OTA_PASSWORD` in `.env`, the
same one the head was built with.

## Pumpkin head

`pio run -e pumpkin -t upload` builds the same head with LED eyes (two crosses on
G25/G21 and G26/G32) instead of servos, from `atom/src/pumpkin_eyes.cpp`. The eyes
glow with the voice where the jaw would flap; blinks and surprised eyes are
shapes. Over WiFi use `-e pumpkin-ota`. LED wiring and the animation test
sketch are in `experiments/pumpkin-eyes/`.

## Debugging reply audio

After each reply the head prints a `frames:` summary and one line per received
frame: arrival time, size, speaker buffer fill, loop stalls, and how long the
socket was held for backpressure. `largest block` must stay above ~24 KB for
TLS to reconnect; below that the head reboots rather than lose the tunnel.
Turn the per-frame lines off with `LOG_REPLY_FRAMES` in `atom/src/config.h`.
