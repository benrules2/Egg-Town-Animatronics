# Egg Town Animatronics: head firmware

A cardboard animatronic head that talks back. You speak, it listens, and it
answers with a flapping jaw and blinking eyes.

It runs on an **M5Stack Atom Echo** with two hobby servos. The Echo streams
your voice over WiFi to a small Python server on your computer, which sends
back the spoken reply.

## What you need

- M5Stack Atom Echo
- 2 small servos (e.g. SG90): one for the jaw, one for the eyes
- USB-C cable
- A computer with Python 3 and [PlatformIO](https://platformio.org/install)
  (the VS Code extension is easiest)

## Wiring

| Servo | Signal pin | Power |
|---|---|---|
| Jaw | G21 | 5V + GND |
| Eyes | G25 | 5V + GND |

## Install

**1. Get the code**

```bash
git clone https://github.com/benrules2/Egg-Town-Animatronics.git egg-town-animatronics
cd egg-town-animatronics/firmware
cp .env.example .env
```

Open `.env` and set `ROBOT_HEAD_OTA_PASSWORD` to any random string. Leave the
tunnel lines blank unless you want the head to work away from home (see
[docs/reference.md](docs/reference.md)).

**2. Flash the head**

Plug in the Atom Echo and run:

```bash
cd atom
pio run -t upload
```

For the custom ESP32-S3 board, use `cd s3` instead (see [s3/README.md](s3/README.md)).

**3. Connect it to WiFi**

The LED turns **yellow** and the head opens a hotspot called
**Robo Head Setup**. Join it from your phone, pick your WiFi network, enter
the password, and leave **Server address** blank.

**4. Start the server**

```bash
cd ../../server/starter
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python server.py --echo
```

The head finds the server on its own. When the LED goes **green**, start
talking. With `--echo` it repeats what you said back to you, which is a good
first test.

## LED colours

| Colour | Meaning |
|---|---|
| Yellow | WiFi setup hotspot is open |
| Red | Joining WiFi |
| Orange | On WiFi, looking for the server |
| Green | Ready, talk to it |
| Purple | Updating |

## Troubleshooting

- **Stuck on orange:** the head and computer must be on the same network. On
  macOS, allow Python through the firewall when asked.
- **Need to change WiFi:** hold the button while plugging it in, until the LED
  turns yellow.
- **Flash doesn't start:** try a different USB cable (some only carry power).

## More

- Update over WiFi, remote access, AI replies, printing a custom face, the
  pumpkin variant: [docs/reference.md](docs/reference.md)
- Custom ESP32-S3 board: [s3/README.md](s3/README.md)
- Server protocol: [docs/server-spec.md](../docs/server-spec.md)
