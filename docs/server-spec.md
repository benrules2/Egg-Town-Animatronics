# Head-to-server protocol

How a head (the firmware in `firmware/`) talks to a server. Two servers in this
repo implement it: `server/starter/`, a minimal one to build your own from, and
`server/medusa/`, the full one. `server/starter/fake_device.py` is a
hardware-free head for tests.

## 1. What it does

The device (an M5Stack Atom Echo, ESP32-PICO-D4, which drives jaw and eye
servos) streams raw mic audio to the server. The server owns all intelligence:

1. **Endpointing.** It decides when the person has finished a real utterance,
   as opposed to noise, a cough, or a false start.
2. **Responding.** It turns the utterance into a reply (STT → brain → TTS, or
   whatever pipeline is configured).
3. **Streaming back.** It sends reply audio to the device as it is produced,
   with low latency.

The device stays dumb: it streams audio, plays what it is sent, and animates
the jaw from playback loudness, unless the server drives the servos (§4.2a).

## 2. Hardware constraints that shape the protocol

- **Half duplex.** The mic and the speaker amp share the I2S clock pin (G33),
  so the device either listens or speaks, never both. While it plays a reply
  the server gets no mic audio, which means no barge-in through the device mic.
  The device sends `listening` when the mic comes back on.
- **Small RAM, no PSRAM.** The reply buffer is about 32 KB, roughly 1 s at
  16 kHz/16-bit mono. Its exact size is in `hello.speaker_buffer_bytes`. The
  server must pace its sending (see §4.4).
- **No codecs on the device for now.** Audio is raw PCM in both directions.
  Uplink is 32 KB/s, which is fine on a LAN. Opus is possible later through a
  protocol version bump.
- **The mic is a cheap PDM part.** Expect a DC offset, low gain, and hiss. The
  server should high-pass filter and normalise before VAD/STT. The device does
  no processing.

## 3. Transport

- WebSocket at `ws://<host>:<port>/ws`. The default port is `8765`.
- **Discovery.** The server must advertise itself over mDNS/DNS-SD as
  `_robohead._tcp` on its LAN address and port, with TXT `path=/ws` and
  `protocol=1`. By default the device finds the server this way, so moving
  house or getting a new DHCP lease needs no reflashing. A fixed host and port
  can be set on the device's WiFi setup page instead. That's needed when the
  server isn't on the same LAN, e.g. in the cloud, where mDNS can't reach. If
  the device can't reach the server for 15 s, it looks it up again.
- **Binary frames** carry audio only: PCM `s16le`, mono.
- **Text frames** carry JSON control messages. Each has a `"type"` field.
  **Both sides must ignore unknown types and unknown fields**, so either side
  can be extended without breaking the other.
- Keepalive: the device sends a WebSocket ping every 10 s and drops the link
  after 2 missed pongs. Most libraries answer pings automatically.
- The device reconnects every 2 s when disconnected. Treat every connection as
  a fresh session. The device holds no conversation state.
- One device per connection. Multiple devices must be supported, keyed by
  `device_id`.

## 4. Protocol (version 1)

### 4.1 Device → server

| Message | When | Fields |
|---|---|---|
| `hello` | First message after connecting | `protocol` (int, 1), `device_id` (MAC string), `mic` {`sample_rate` 16000, `format` "s16le", `channels` 1, `frame_samples` 640}, `speaker_buffer_bytes` (int), `full_duplex` (bool, false), `calibration` {…} (optional, §4.2b), `features` (optional list, see §4.2a), `body` (optional, §4.2b) |
| `listening` | Mic stream (re)started: after connecting, after a reply finishes, or after a cancel | — |
| `playback_done` | The last reply sample has left the speaker | — |
| `calibration` | After a `calibration_save`, confirming what was stored | `calibration` {…} (§4.2b) |
| *binary* | While listening: one mic frame of `frame_samples` samples (40 ms) | — |

### 4.2 Server → device

| Message | Meaning | Fields |
|---|---|---|
| `audio_start` | A reply begins. The device switches from mic to speaker. | `sample_rate` (int, any rate the ESP32 I2S can clock; 16000/22050/24000 are all fine), `format` "s16le", `channels` 1 |
| *binary* | Reply PCM. Any length, but it must be an even number of bytes. 20–60 ms chunks are recommended. | — |
| `audio_end` | No more audio for this reply. The device drains its buffer, then sends `playback_done` + `listening`. | — |
| `audio_cancel` | Stop playing now and drop anything queued. The device sends `listening`. | — |

The device ignores binary frames that arrive outside `audio_start`…`audio_end`.

### 4.2a Server-driven servos (optional)

Newer firmware lists `"features": ["drive", "jaw_track"]` in `hello`. A server
that sees `drive` may take over the servos; one that doesn't leaves the head
animating itself (random blinks, jaw from playback loudness), as before.

| Message | Meaning | Fields |
|---|---|---|
| `drive` | Who moves what. The head stops its own animation for each part the server takes, and takes everything back when the connection drops. | `jaw` (bool), `eyes` (bool) |
| `eyes` | Move the eyes now. | `pose` "open", "blink" or "surprised"; `ms`: back to open after this long (0 = stay) |

**Jaw track.** When the server drives the jaw, its `audio_start` adds
`jaw_ms` (the starter uses 20). Every binary frame of that reply then starts
with a header: `[n][cue][n bytes: jaw percent open, 0..100]`, followed by the
PCM. Jaw value *i* is due when the speaker reaches the frame's first PCM byte
plus *i* × `jaw_ms` of audio. The cue (0 none, 1 surprised, 2 blink) is due at
the frame's first byte. The device times these by how much audio it has played,
not by arrival, so WiFi jitter can't put the mouth out of step with the voice.

### 4.2b What the head is made of: `body` and `calibration` (optional)

Heads differ: the classic head has servo eyes and jaw, the pumpkin has a servo
jaw and LED eyes, and a stage or Meet head is a face drawn on a screen. Each says what it
is in `hello`, and the server decides from that what to animate, when, and how
the config page calibrates it. The head describes; it doesn't decide.

**`body`** names the parts the server can drive (`jaw`, `eyes`, as in `drive`)
and what each one is:

```json
"body": {
  "kind": "pumpkin",
  "parts": {
    "jaw":  { "type": "servo", "noisy": true },
    "eyes": { "type": "led", "noisy": false, "poses": ["open", "blink", "surprised"] }
  }
}
```

- `kind`: free text, shown on the config page ("servo", "pumpkin", "face").
- `type`: `servo`, `led`, `virtual`, or anything else.
- `noisy`: moving the part makes a sound the room's mics would hear. Defaults
  to true for a `servo`, false otherwise. The server mutes the mics only for
  noisy moves, and only holds noisy eyes still while someone is talking;
  silent eyes blink whenever they're due.
- `poses`: the `eyes` poses the part can show. The server sends only these, in
  `eyes` messages and as jaw-track cues.
- The server drives only the parts listed (`drive` says `false` for the rest).

There's no `body` from older firmware. The server then assumes the classic
head: a servo jaw and servo eyes (`open`, `blink`, `surprised`), all noisy.

**`calibration`** lists the settings the head can be calibrated with. The
config page draws a slider for each one, grouped by `part` (this is the
pumpkin's; the classic head lists its five servo angles the same way):

```json
"calibration": {
  "saved": false,
  "fields": [
    { "key": "jaw_closed",      "label": "Closed",             "part": "jaw",  "unit": "°", "min": 0, "max": 180, "value": 47 },
    { "key": "jaw_open",        "label": "Open",               "part": "jaw",  "unit": "°", "min": 0, "max": 180, "value": 4 },
    { "key": "eyes_brightness", "label": "Brightness",         "part": "eyes", "unit": "%", "min": 5, "max": 100, "value": 100 },
    { "key": "eyes_idle",       "label": "Resting glow",       "part": "eyes", "unit": "%", "min": 0, "max": 100, "value": 60 },
    { "key": "eyes_talk_floor", "label": "Glow between words", "part": "eyes", "unit": "%", "min": 0, "max": 100, "value": 30 }
  ]
}
```

`saved` is true once the head has a stored calibration (otherwise it's
running on its defaults). Leave `calibration` out, or send no `fields`, if
there's nothing to calibrate. Older firmware sends the five servo angles as
flat keys instead (`jaw_closed`, `jaw_open`, `eyes_open`, `eyes_blink`,
`eyes_surprised`, 0–180, plus `saved`). The server reads those as five degree
fields.

While the page is open, it sends:

| Message | Meaning | Fields |
|---|---|---|
| `calibration_preview` | Show this value now, without storing it. The head pauses its own and the server's animation while previewing. | `key`, `value` (int, within the field's range) |
| `servo` | The same, for older firmware (flat calibration): move a servo. | `joint` "jaw" or "eyes", `angle` |
| `calibration_save` | Store these values. One per field, keyed by `key`. The head replies with a `calibration` message holding what it stored. | `{key: value, …}` |
| `calibrate_end` | The page is done. Go back to normal. | — |

The server keeps a copy of each head's saved values, so the page can restore
them if the head's flash is wiped. It offers the copy only if its keys match
the head's current fields.

### 4.3 Session flow

```
device                                server
  |-- hello -------------------------->|
  |-- listening ---------------------->|   state: LISTENING
  |== mic frames (40ms each) =========>|   VAD/endpointing on every frame
  |== ... ===========================>|   end of utterance detected
  |                                    |   state: THINKING (keep ignoring/ buffering mic)
  |<-------------------- audio_start --|   state: SPEAKING
  |<========== reply PCM (paced) ======|   device stops mic, prebuffers 150ms, plays
  |<---------------------- audio_end --|
  |-- playback_done ------------------>|
  |-- listening ---------------------->|   state: LISTENING
```

Mic frames keep arriving during THINKING, until the device gets
`audio_start`. The server may use them, for example to notice that the person
kept talking, abandon the turn, and keep listening without ever sending
`audio_start`.

### 4.4 Pacing and flow control

The device buffers at most `speaker_buffer_bytes` and drops whatever overflows.
The server must:

- Send at real time plus a bounded lead. The server targets 500 ms, capped
  by `speaker_buffer_bytes` after reserving 150 ms for startup buffering and
  one 40 ms frame. Devices that omit their capacity retain the legacy 300 ms
  lead. Never go more than `speaker_buffer_bytes` ahead of playback.
- Send the first audio as soon as possible. The device starts playing once it
  has 150 ms queued, or immediately on `audio_end` for short clips.
- Not worry about underruns. If TTS stalls mid-reply the device plays silence
  and carries on when more data arrives.

The server logs the selected lead at reply start and reports frame gaps or
blocked sends over 80 ms. End-of-reply timing includes the maximum gap and
blocked-send duration. These measure server-side feeding, not device receipt
or buffer underruns; network delays after a successful send are not measured.

For AI replies, normal conversation and chorus audio is fully generated before
`audio_start`, then streamed with the pacing above. This trades initial response
latency for uninterrupted feeding between generated sentences. Fillers and
tool announcements in those replies wait too. Hive-mind and deep-thinking
sequences retain their incremental, overlapping clip scheduling.

AI head playback uses 16 kHz mono PCM, resampled from the voice model's 24 kHz
output before framing and jaw tracking. This reduces audio traffic from 48 KB/s
to 32 KB/s and gives a fixed-size speaker buffer 50% more audio time. Voice
previews and bridge copies retain the original model rate.

## 5. Server architecture (the "super configurable" part)

Build the server as a per-session pipeline of swappable stages, chosen by
config with no code changes:

```
mic PCM → [preprocess] → [VAD / endpointer] → [STT] → [brain] → [TTS] → [postprocess] → device
                                    ↑                                  |
                                    └────── turn-taking policy ────────┘
```

| Stage | Interface (sketch) | Candidates |
|---|---|---|
| preprocess | `frame → frame` | high-pass/DC removal, AGC, noise suppression (RNNoise), resample |
| endpointer | `feed(frame) → events {speech_start, speech_end(utterance), …}` | energy gate (the starter's), Silero VAD, WebRTC VAD, a semantic end-of-turn model, streaming-STT endpointing |
| STT | streaming or batch `audio → text (+ partials)` | Whisper (local/faster-whisper), Deepgram, other cloud STT |
| brain | `transcript + history → reply text stream (+ actions)` | Claude via the Anthropic API, rules, echo, a scripted persona |
| TTS | `text stream → PCM stream` | Piper (local), ElevenLabs, OpenAI, Cartesia; must stream |
| postprocess | `PCM → PCM` | resample to the device rate, loudness normalisation, pitch/robot effects |

Requirements:

- **Config file** (YAML/TOML) that selects an implementation and its parameters
  for each stage. Per-device overrides are keyed by `device_id`. Hot reload is
  nice to have.
- **Streaming end to end.** TTS starts on the brain's first sentence, and audio
  goes out as soon as TTS yields it. Target: under 1.0 s from end of speech to
  first audio on a LAN with fast cloud services.
- **Turn-taking policy** sits apart from the VAD. It covers minimum utterance
  length, end-silence timeout, max utterance length, an optional wake word,
  ignoring audio while THINKING versus restarting the turn, and a cooldown
  after replies (so the room's echo of the reply isn't mistaken for speech).
- **Brain actions (future).** The brain can emit non-audio events, such as an
  emotion that drives the "extreme" eyes. These go to the device as new JSON
  message types, which older firmware ignores per §3.
- **Observability.** Log each turn's timings (speech end → STT done → first
  brain token → first TTS audio → audio_start). Optionally save each
  utterance's WAV and transcript.
- **Stage tests.** Each stage is testable in isolation. Use
  `fake_device.py`-style clients for end-to-end tests.

## 6. Future protocol extensions (reserve, don't build yet)

- `hello.codecs` / `audio_start.format: "opus"` for compressed audio.
- `expression` messages (server → device) for eyes and emotions, with jaw
  hints such as visemes, so the jaw isn't driven only by loudness.
- `button` events (device → server), e.g. push-to-talk or "stop talking".
- `config` messages (server → device) to tune device-side settings remotely.
- Full-duplex/barge-in if the hardware gets a separate mic (`full_duplex: true`).

## 7. Running the starter server

```bash
cd server/starter
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python server.py --echo            # parrot back what it heard (advertises over mDNS)
.venv/bin/python server.py --beep            # beep after each utterance
.venv/bin/python server.py --pipeline        # your STT -> brain -> TTS, from my_pipeline.py
.venv/bin/python fake_device.py              # test without hardware
```
