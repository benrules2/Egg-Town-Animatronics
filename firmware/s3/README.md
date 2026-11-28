# Robo Head: echo-s3 build

The same firmware as `../atom/` (Atom Echo), built for the custom
**echo-s3** board: ESP32-S3-WROOM-1-N16R8, ICS-43434
I2S mic, MAX98357A 3W amp, servo headers S1–S4 on 5V (J4–J7 on the silkscreen).

```bash
cd s3
pio run -t upload && pio device monitor
```

- **Flashing:** goes over the board's USB-C directly (native USB, no adapter).
- **Download mode:** if the port doesn't show up, hold **BOOT**, tap **RESET**, then release BOOT.
- **WiFi updates:** `pio run -e ota -t upload --upload-port <ip>` works as before.
- **Tunnel settings:** read from `s3/.env`, or from `../.env` (shared with `atom/`) if there's no `.env` in this folder.

## Differences from the Atom Echo build

| | Atom Echo | echo-s3 |
|---|---|---|
| Jaw / eye servos | G21 / G25 | **S1 / S2** headers, **J4 / J5** on the silkscreen (GPIO10 / GPIO11), plus S3/S4 (J6/J7) free. Pins: G, +, S from the label |
| Servo power | 5V pin on the Echo | 5V rail with a 470 µF bulk cap; use a 5V/3A USB-C supply |
| Mic | SPM1423 PDM on the speaker's clock | ICS-43434 I2S on its own pins (I2S1) |
| Speaker | NS4168 | MAX98357A, switched off (GPIO8) whenever it isn't speaking |
| Status LED | G27 | GPIO48 |
| Button | G39 (front) | GPIO0 (**BOOT**) |
| Speaker buffer | internal RAM | PSRAM, so it no longer competes with TLS |

**WiFi setup hotspot:**
- On the Echo, you hold the button while powering on.
- Here, power on first, then hold BOOT for about 1 second within the first 3 seconds. The LED goes yellow while you hold it.
- Holding BOOT *while* plugging in puts the S3 into USB flashing mode instead.

**Mic levels:**
- The gate thresholds in `config.h` were tuned on the Echo's mic. `MIC_SHIFT = 14` is a first guess to land speech in a similar range.
- On first boot, watch the serial `level` lines while talking and adjust either `MIC_SHIFT` (lower = louder, 6 dB per step) or the gate values.
- On first listen the firmware also logs `audio: mic is on I2S slot N`, which confirms it found the mic.

**Not yet used:**
- Mic and speaker could run at the same time on this board, e.g. so you can interrupt it, but the firmware still alternates like the Echo.
- Servos S3/S4 and the Qwiic port are free.

Shared code (`link.cpp`, `animatronics.cpp`) is a copy of
`../atom/src/`. Port changes across by hand until the two builds are merged behind a
board flag.
