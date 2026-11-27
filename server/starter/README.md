# Starter server

The smallest server a head can talk to, plus the pieces to build your own.
It handles the protocol for you (discovery, endpointing, half duplex, pacing,
the jaw track), so all you write is speech-to-text, a brain and a voice.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python server.py --echo        # the head repeats what you say
```

Start with `--echo`. When the head's LED goes green and it repeats you back,
the mic, WiFi and speaker all work. Then fill in `my_pipeline.py` and run
`server.py --pipeline`.

## The pieces

| File | What it is |
|---|---|
| `server.py` | Runs it: accepts heads, gets each utterance answered, advertises over mDNS. |
| `head.py` | `Head`: one connected head. `async for utterance in head.utterances()`, `await head.say(pcm, rate)`, `head.eyes("blink")`, `head.take_over()`. |
| `brain.py` | The interfaces you implement (`SpeechToText`, `Brain`, `TextToSpeech`), `Pipeline` to chain them, and `Echo`, `Beep` and `ParrotBrain` that need nothing installed. |
| `my_pipeline.py` | **Yours to fill in.** Three classes with a `NotImplementedError` each. |
| `audio.py` | An energy endpointer, WAV helpers, and the jaw track. |
| `protocol.py` | The protocol's constants and messages (see `../../docs/server-spec.md`). |
| `fake_device.py` | A pretend head, to test without hardware. |
| `test_starter.py` | End-to-end tests with a pretend head (`python -m unittest test_starter`). |

## Filling in `my_pipeline.py`

Each piece is one method:

```python
class MySpeechToText:
    def transcribe(self, pcm: bytes, rate: int) -> str: ...      # 16 kHz s16le mono in

class MyBrain:
    def reply(self, text: str, history, head: str) -> str: ...   # what to say back

class MyTextToSpeech:
    def speak(self, text: str) -> tuple[bytes, int]: ...         # s16le mono PCM, rate
```

Use any speech-to-text, chat model and voice you like, cloud or local. A few
tips from building the full server (`../medusa`):

- Tell the brain to answer in one or two short spoken sentences with no
  markdown. Long answers feel slow on a head.
- The Atom Echo's mic is quiet and hissy. Many speech-to-text models
  "hear" words in a servo's whirr, so drop very short or empty transcripts.
- Small speakers sound better with a bit of gain and less bass.
- Keep API keys in environment variables, not in the code.

## Going further

- `--drive` moves the jaw from the server, in time with the audio, for heads
  whose firmware allows it (`"drive"` in their hello). Your code can then also
  send eye poses with `head.eyes(...)`.
- For lower latency, stream: `reply = head.stream(rate)`, then
  `await reply.begin()`, `await reply.write(pcm)` for each sentence as your
  TTS makes it, and `await reply.end()`. That means replacing `Pipeline` with
  your own loop in `server.converse`.
- Want rooms of heads talking to each other, characters, voice cloning, a
  web config page? That's what `../medusa` does; read it for ideas.
