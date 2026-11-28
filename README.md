# Egg Town Animatronics

Talking animatronic heads. Each head is an ESP32 with a mic, a speaker and a
couple of servos (a jaw that flaps, eyes that blink). It streams what it hears
over WiFi to a server, and plays back what the server says.

```
head mic --WiFi--> server: when did they stop talking? -> speech-to-text -> brain -> voice
head speaker <---- reply audio, with the jaw moving in time
```

## What's here

| Folder | What it is |
|---|---|
| [`firmware/`](firmware/) | The head firmware (PlatformIO): M5Stack Atom Echo in `atom/`, a custom ESP32-S3 board in `s3/`. **Start here.** |
| [`server/starter/`](server/starter/) | A minimal server to build your own from. `--echo` works out of the box; fill in speech-to-text, a brain and a voice in `my_pipeline.py`. |
| [`server/medusa/`](server/medusa/) | The full server: rooms of heads talking to each other, characters, voice cloning, scenes, singing, a web config page and an on-screen Stage. Needs a GPU (or Apple silicon) and a Cohere API key. |
| [`docs/server-spec.md`](docs/server-spec.md) | The head-to-server protocol, if you want to write a server from scratch. |

## Build guide

A step-by-step write-up (work in progress): printing and assembling the head, wiring the
Atom Echo or the custom board, and flashing it: [`docs/build-guide/`](docs/build-guide/README.md).

## Quick start

1. Flash a head: [`firmware/README.md`](firmware/README.md).
2. Run the starter server with `--echo`: the head repeats what you say.
3. Then either fill in your own pipeline (`server/starter/my_pipeline.py`),
   or set up the full server (`server/medusa/README.md`): it runs on your own
   computer, heads find it on your WiFi, and its config page is at
   http://localhost:8080.

## Voices and characters

No voice recordings ship with this repo. The full server clones a voice from a
short WAV clip you add yourself (`server/medusa/server/voices/`, which is
gitignored), or designs one from a description. Only clone the voice of
someone who has agreed to it.
