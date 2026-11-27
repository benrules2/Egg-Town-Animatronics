# Pumpkin eyes (experiment)

LED eyes for a talking pumpkin on an M5Stack Atom Echo. No audio and no
servos yet: just the eye animations, plus WiFi updates.

## Wiring

Each eye is a cross: a vertical bar of 3 LEDs and 2 side LEDs. That's four
PWM channels, active high: pin -> resistor -> LED anode(s), all cathodes to
GND. To remap pins, edit `CHANNELS` at the top of `src/main.cpp`.

| Channel | GPIO | LEDs |
|---|---|---|
| 0 | 25 | left eye, vertical |
| 1 | 21 | left eye, sides |
| 2 | 26 | right eye, vertical (Grove) |
| 3 | 32 | right eye, sides (Grove) |

I2S is never started. The speaker amp's clock and data pins (G19, G22) are
held low so it can't buzz, and the PWM runs at 30 kHz, above hearing. G33 is
the amp's frame clock and the mic clock, both inputs, so it's safe to drive.
G23 is the mic's data line, which the mic shouldn't drive while it has no
proper clock. G25 is borrowed from the DAC pins while prototyping (G32, on the
Grove port, is the spare).

## Animations

They cycle automatically, 2.5 s each (`ANIM_MS`); tap the button to skip to the
next one. The name prints on serial (115200).

open, identify, slits/sides, blink, wink left, wink right, cat slit, squint, spin,
crazy, ping-pong, sleepy, strobe, police, scanner, cross strobe, lightning,
computing, flicker, heartbeat, glare, talk-sync (stub)

Set `ONLY_ANIMATION` to one name to stay on it (handy for wiring checks).

Talk-sync follows `audioLevel()`, which fakes
syllables for now. Later it will follow the voice.

## Flashing

USB, from this folder:

```bash
pio run -e pumpkin -t upload && pio device monitor
```

Over WiFi (the board joins the network in `../../.env`, `PUMPKIN_WIFI_SSID` and
`PUMPKIN_WIFI_PASSWORD`, using the heads' `ROBOT_HEAD_OTA_PASSWORD`):

```bash
pio run -e ota -t upload --upload-port pumpkin-6ff0.local   # or its IP
```

The name is `pumpkin-` plus the last 4 hex digits of the MAC (printed at boot).
